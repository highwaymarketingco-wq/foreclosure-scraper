#!/usr/bin/env python3
"""Resolve address-less Anderson SC leads to a parcel from the offline assessor roll.

Anderson was a wall for the name resolver (no owner column on the live viewer, ACPASS is
login-walled, the live County_Parcels layer stopped publishing owners). The 2026-08-03
bulk roll on disk (data/sc_parcel_mailing.db) holds 113,406 Anderson owners and
sc_parcel_mailing.lookup_by_owner searches it offline, exact/strong matches only. It had
no callers until enrichment_resolve_name_to_property gained an `offline_roll` backend.

Zero network requests. --apply resolves the leads, then fills their owner mailing from the
same roll (enrich_owner_mailing checks the roll first, exact-key), so a resolved lead
leaves with parcel, situs, value and a mailing address.

REWRITTEN 2026-12-14: was load_board() (~3GB for the whole board) to find and mutate what a
real run resolves for roughly 190-250 of a ~1,500-candidate population (confirmed via
--dry-run: 1,567 address-less Anderson leads board-wide today, 191 of them a clean "unique"
match). The candidate population itself was never the memory problem -- load_board()'s own
FULL-BOARD materialization was, purely to reach a tiny subset of it.

Streamed the collection side the same way resolver_backfill_parcel.py already does (fixed
2026-09-29, same shape: resolve a few thousand leads out of a much larger board, land only
those via patch_existing_rows() -- see that function's own docstring, which names
resolver_backfill_parcel.py as "the concrete case"): iter_board_rows() with a cheap dict-level
pre-filter (_is_candidate, unchanged) before ever calling Listing.model_validate(), so only the
~1,567 candidates are ever materialized as real Listing objects -- not the other ~912k rows.

The patch side is different from every other fix this week, deliberately: this resolver calls
BOTH enrichment_address_backfill._populate_from_attrs() (itself calling enrichment_arcgis.
_apply_attrs()) AND enrichment_gis_attrs.apply_gis_attrs() -- three separate, independently-
maintained functions whose COMBINED mutation surface spans at least a dozen top-level Listing
fields (street_address, city, zip_code, latitude, longitude, parcel_id, zoning, acreage,
year_built, bedrooms, bathrooms, living_sqft, tax_value, property_kind) plus several raw["gis"]
sub-keys (owner, owner_match_strategy, mailing, exemption, last_sale, cohort flags) -- too
broad and too likely to grow without this script noticing to safely hand-enumerate, unlike
every earlier fix this week's 1-3 known fields. Captured instead via a before/after
Listing.model_dump(mode="json") diff on just the small candidate set (mode="json", not the
bare model_dump(), because patch_existing_rows() writes patch values straight into the board's
JSON without re-validating them -- bare model_dump() leaves a datetime field as a live
datetime object, which json.dump() cannot serialize; verified model_dump() itself deep-copies
`raw`, so a before-snapshot is a true pre-mutation copy, immune to the later in-place
mutation). This makes the patch provably complete regardless of which of the three functions
(or a future fourth) actually changed something, with no enumeration to keep in sync.

Each target's dedupe_key() is captured BEFORE the resolver runs, not after -- an unresolved
lead's key uses its address/case/url branch (dedupe_key()'s first, parcel, branch needs a
parcel_id, which none of these candidates have yet); a fresh call AFTER resolution would jump
to the parcel branch, a DIFFERENT key than the one the row already carries on the board today.
Same hazard, same fix, as resolver_backfill_parcel.py's own "Identity MUST be captured before
resolution mutates li.parcel_id" comment.

No chunking/checkpointing added (unlike resolver_backfill_parcel.py): that script's resolver
makes live ArcGIS network calls that can hang for hours across tens of thousands of candidates,
so it checkpoints to survive a crash mid-run. This resolver is explicitly zero-network
(offline sqlite lookups) over ~1,567 candidates -- a single pass finishes fast enough that
chunking would add complexity with no real benefit.

The board-writer lock now wraps only the final patch_existing_rows() call, not the streaming
collection or the (zero-network) resolution -- neither touches the board file, so neither
needs exclusive access. Same deliberate narrowing as every other fix this week.

    python scripts/resolve_anderson_from_roll.py            # streams the board, counts only
    python scripts/resolve_anderson_from_roll.py --apply    # writes via a brief lock window
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import foreclosure_scraper.enrichment_resolve_name_to_property as R  # noqa: E402
import foreclosure_scraper.sc_parcel_mailing as pm  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_owner_mailing import enrich_owner_mailing  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

COUNTY = "Anderson"


def _is_candidate(state, county, street, parcel) -> bool:
    return (state == "SC" and (county or "").replace(" County", "").strip() == COUNTY
            and not (street or "").strip() and not (parcel or "").strip())


def _classify(R, pm, name: str) -> str:
    """unique | ambiguous | none, by the resolver's own rules on offline roll rows."""
    cfg = R._offline_roll_cfg(COUNTY)
    if cfg is None:
        return "no_roll"
    for party in R._split_joint(name):
        rows = R._offline_roll_rows(cfg, party)
        hits = R._strict_matches(rows, cfg["owner_field"], party)
        if not hits:
            continue
        parcels = {R._row_parcel(r, cfg["parcel_field"]) for _k, r in hits}
        return "unique" if len(hits) == 1 or len(parcels) == 1 else "ambiguous"
    return "none"


def _dry_run() -> int:
    c: Counter = Counter()
    for r in iter_board_rows():
        if not _is_candidate(r.get("state"), r.get("county"), r.get("street_address"), r.get("parcel_id")):
            continue
        ns = SimpleNamespace(owner_name=r.get("owner_name"), defendant=r.get("defendant"))
        name = R._lead_name(ns)
        c["address-less Anderson leads"] += 1
        if not name:
            c["no usable name"] += 1
            continue
        prov = (r.get("raw") or {}).get("resolved_from_name") or {}
        if prov.get("queried"):
            c["already queried"] += 1
            continue
        c["would try: " + _classify(R, pm, name)] += 1
    for k, n in sorted(c.items()):
        print(f"  {n:6,}  {k}")
    print("\nDRY RUN, nothing written. Re-run with --apply.")
    return 0


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _diff_dump(before: dict, after: dict) -> dict | None:
    """Every top-level field that changed since `before` (a Listing.model_dump(mode="json")
    snapshot taken pre-mutation), plus a one-level raw sub-diff matching patch_existing_rows'
    own merge depth. None when nothing changed. Deliberately field-agnostic -- see the
    module docstring for why this resolver's combined mutation surface is too broad and too
    likely to grow to safely hand-enumerate."""
    patch: dict = {}
    for key, before_val in before.items():
        if key == "raw":
            continue
        after_val = after.get(key)
        if after_val != before_val:
            patch[key] = after_val
    raw_before = before.get("raw") if isinstance(before.get("raw"), dict) else {}
    raw_after = after.get("raw") if isinstance(after.get("raw"), dict) else {}
    raw_patch = {k: v for k, v in raw_after.items() if raw_before.get(k) != v}
    if raw_patch:
        patch["raw"] = raw_patch
    return patch or None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not args.apply:
        return _dry_run()

    docs = REPO / "docs"

    # No lock needed yet: a read-only stream + the zero-network resolver, neither of
    # which touches the board file. patch_existing_rows() re-streams the board fresh
    # at write time and matches by key, so a snapshot that's gone slightly stale by
    # then is still applied correctly -- same trade-off every other fix this week made.
    scanned = 0
    targets: list = []
    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        if not _is_candidate(rec.get("state"), rec.get("county"),
                              rec.get("street_address"), rec.get("parcel_id")):
            continue
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001 - a malformed row must not crash the whole run
            continue
        targets.append(li)
    print(f"board rows: {scanned:,}; address-less Anderson leads: {len(targets):,}", flush=True)

    # Identity + a full before-snapshot, captured BEFORE resolution can change either --
    # see the module docstring.
    pre = [(_dedupe_key(li), li.model_dump(mode="json")) for li in targets]

    stats = asyncio.run(R.enrich_resolve_name_to_property(targets))
    print("resolver:", {k: v for k, v in stats.items() if v}, flush=True)
    resolved = [li for li in targets if (li.parcel_id or "").strip() or (li.street_address or "").strip()]
    if resolved:
        print("owner_mailing (offline roll):",
              asyncio.run(enrich_owner_mailing(resolved, max_concurrency=2)), flush=True)

    key_counts: dict = {}
    for key, _ in pre:
        if key is not None:
            key_counts[key] = key_counts.get(key, 0) + 1

    patches: dict = {}
    for li, (key, before) in zip(targets, pre):
        if key is None or key_counts.get(key, 0) > 1:
            continue
        patch = _diff_dump(before, li.model_dump(mode="json"))
        if patch is not None:
            patches[key] = patch

    if not patches:
        print(f"wrote board: {scanned:,} rows; resolved 0 of {len(targets):,} (nothing changed)")
        return 0

    with board_lock(REPO, owner="resolve_anderson_from_roll"):
        result = patch_existing_rows(
            patches, {"resolve_anderson_from_roll": {"targets": len(targets), "resolved": len(resolved)}},
            docs_dir=docs)
    print(f"patched {len(patches)} rows (applied={result.get('applied', 0)}); "
          f"resolved {len(resolved):,} of {len(targets):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
