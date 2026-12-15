#!/usr/bin/env python3
"""One-time catch-up for enrichment_owner_mailing.py against Spartanburg SC.

2026-12-15 FOLLOW-UP to enrichment_cama_condition.py's fallback_pin_field fix
(21174aae/98273827): that investigation found 85.5% of Spartanburg's untagged
condition_cama residual carries GISParcelNumber, not MAPNUMBER, as parcel_id
-- the SAME layer owner_mailing's "SC:Spartanburg" entry reads. Checked
whether the identical fallback helps owner_mailing too, and it does, but NOT
for free: GISParcelNumber "is NOT unique (condos share a polygon)" (this
module's own pre-existing comment) -- unlike condition/grade/year (a
building-level fact, safe even when ambiguous), owner name and mailing
address are per-UNIT facts, so a naive copy would have silently put the
WRONG PERSON'S name/address on a lead. Fixed properly first (bf445752): a
uniqueness guard in _match_attrs()'s alt-field path that skips (never
guesses) when a GISParcelNumber value resolves to more than one distinct
MAPNUMBER -- live-confirmed 29/1,767 real values collide this way (up to
15-way), and the guard correctly refuses all of them. THEN wired
"alt_parcel": "GISParcelNumber" into the real SC:Spartanburg config.

patch_owner_mailing.py (the only other backfill mechanism) already picked up
a handful of these live (commit dd0a8cc9: 3 of 1,030 board-wide resolves this
run were Spartanburg GISParcelNumber matches) -- but it draws its OM_MAX=6,000
targets from the board's WHOLE 256K-row backlog, not scoped to Spartanburg, so
Spartanburg's own ~30K-row residual only gets a thin, incidental slice per
run. This script is the Spartanburg-scoped version, same shape as
backfill_spartanburg_cama_condition.py, so the fix's yield for THIS county can
be measured and applied directly instead of waiting on many more board-wide
passes to randomly sample into it.

Reuses enrichment_owner_mailing.is_target() verbatim (its own docstring:
"so patch_owner_mailing.py's bounded streaming pass can reuse this EXACT
targeting predicate ... instead of re-deriving the same logic a second time")
-- this script is exactly that same kind of caller, just county-scoped.

Unlike cama_condition's backfill, owner_mailing can touch several top-level
Listing fields beyond raw (year_built/living_sqft/bedrooms/bathrooms/
tax_value/market_value/assessed_value, filled only when missing; parcel_id
only when the lead had none at all -- never for this residual, since every
row here already has a parcel_id, just the wrong-field one) plus two raw
keys beyond owner_mailing itself (cama, distressed) -- all watched below.

    python scripts/backfill_spartanburg_owner_mailing.py --dry-run --max-sample 2000
    python scripts/backfill_spartanburg_owner_mailing.py --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_spartanburg_owner_mailing.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_owner_mailing import (  # noqa: E402
    enrich_owner_mailing, is_target,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

COUNTY = "Spartanburg"
STATE = "SC"
_RAW_WATCH_KEYS = ("owner_mailing", "cama", "distressed")
_SCALAR_WATCH_KEYS = (
    "year_built", "living_sqft", "bedrooms", "bathrooms",
    "tax_value", "market_value", "assessed_value", "parcel_id",
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-sample", type=int, default=0,
                     help="cap candidate rows (0 = no cap, the full county)")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    print(f"streaming board for {COUNTY}, {STATE} rows -- is_target() "
          f"(reachable, has a parcel_id or street_address, not already mailed, "
          f"not a tax-sale-overage lead)...")
    keyed: dict[str, Listing] = {}
    before_raw: dict[str, dict] = {}
    before_scalar: dict[str, dict] = {}
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("county") or "").strip() != COUNTY or (rec.get("state") or "").strip() != STATE:
            continue
        li = Listing.model_validate(rec)
        if not is_target(li):
            continue
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        keyed[key] = li
        before_raw[key] = {k: copy.deepcopy(li.raw.get(k)) if isinstance(li.raw, dict) else None
                            for k in _RAW_WATCH_KEYS}
        before_scalar[key] = {k: getattr(li, k) for k in _SCALAR_WATCH_KEYS}
        if args.max_sample and len(keyed) >= args.max_sample:
            break

    print(f"candidate rows this run: {len(keyed):,}")
    print("running enrich_owner_mailing() (per-listing cascading GIS resolve, "
          "concurrency=6)...")

    async def run():
        return await enrich_owner_mailing(list(keyed.values()), max_concurrency=6)

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")

    patches: dict[str, dict] = {}
    for key, li in keyed.items():
        after_raw = {k: li.raw.get(k) if isinstance(li.raw, dict) else None for k in _RAW_WATCH_KEYS}
        raw_patch = {k: after_raw[k] for k in _RAW_WATCH_KEYS if after_raw[k] != before_raw[key][k]}
        patch: dict = {}
        if raw_patch:
            patch["raw"] = raw_patch
        for k in _SCALAR_WATCH_KEYS:
            after_v = getattr(li, k)
            if after_v != before_scalar[key][k] and after_v is not None:
                patch[k] = after_v
        if patch:
            patches[key] = patch

    print(f"rows changed: {len(patches):,}")
    absentee_n = out_of_state_n = distressed_n = cama_n = 0
    fallback_n = 0  # a GISParcelNumber-shaped parcel_id -- resolved via the new alt_parcel path
    import re
    gis_shape = re.compile(r"^\d{4}-\d{2}-\d{4}\.\d{2}\Z")
    for key, p in patches.items():
        om = (p.get("raw", {}) or {}).get("owner_mailing")
        if isinstance(om, dict):
            if om.get("absentee"):
                absentee_n += 1
            if om.get("out_of_state"):
                out_of_state_n += 1
        if (p.get("raw", {}) or {}).get("distressed") is True:
            distressed_n += 1
        if "cama" in (p.get("raw", {}) or {}):
            cama_n += 1
        pid = (keyed[key].parcel_id or "").strip()
        if gis_shape.match(pid):
            fallback_n += 1
    print(f"  absentee: {absentee_n:,} | out_of_state: {out_of_state_n:,} | "
          f"cama distress stamped: {cama_n:,} | newly distressed: {distressed_n:,}")
    print(f"  via GISParcelNumber fallback (parcel_id shape DDDD-DD-DDDD.DD): {fallback_n:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print("  ", key, p)
        return 0
    if not patches:
        print("nothing to patch.")
        return 0

    with board_lock(REPO, owner="backfill_spartanburg_owner_mailing", wait=3600, poll=10):
        pstats = patch_existing_rows(
            patches, {"backfill_spartanburg_owner_mailing": len(patches)}, docs_dir=docs_dir)
    print(f"patch_existing_rows: {pstats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
