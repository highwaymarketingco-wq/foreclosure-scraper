#!/usr/bin/env python3
"""Clear divorce stamps that were searched with the wrong name order.

Found 2026-09-18: enrichment_sc_divorce._name_parts read every name as county-
GIS SURNAME-FIRST, but court-party / probate-notice sources (sc_public_index,
sc_probate_notices.*) store Title Case FIRST [MIDDLE] LAST. Those leads were
searched as last=KRYSTAL, first=HENDERSON. Live check on 40 sc_public_index
leads: old parser 0 hits, fixed parser 11 (27.5%). So a stamp on such a lead,
whether "no divorce" or a hit, came from the wrong person and must be redone.

Selects SC core-county, non-entity leads that carry raw['divorce'] whose search
the pre-fix parser built differently from the fixed one (so unchanged names are
untouched), removes raw['divorce'] and the 'divorce' distress category it added, and
leaves them in the never-checked pool for backfill_sc_divorce.py to search
correctly. --dry-run (default) only counts.

REWRITTEN 2026-12-14: both branches used to start with `rows = load_board(REPO /
"docs")` unconditionally -- even counting how many stamps were affected meant
materializing the whole board (the same OOM risk backfill_sc_divorce.py's own
rewrite this same day fixed; see that script's docstring for the board-size
numbers). needs_reset() is a pure per-row predicate with no cross-row ranking or
cap, so (unlike backfill_sc_divorce.py) a single streaming pass is enough: build a
Listing only for a row that already passes needs_reset(), never for the rest of
the board. Both --dry-run and --apply now share this one pass; --apply additionally
diffs and patches via patch_existing_rows(), carrying the row's FULL, real
distress_stack in the patch (not a slim copy) -- it mutates in place via
`ds["categories"] = [...]`, and patch_existing_rows() merges raw only one level
deep, so a partial dict there would silently destroy sibling fields (tier/score/
stack/signals).

    python scripts/reset_divorce_wrong_order.py            # count only
    python scripts/reset_divorce_wrong_order.py --apply
"""
from __future__ import annotations

import argparse
import copy
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_sc_divorce import _COUNTY_CODE, _name_parts  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import is_entity  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")
_RAW_WATCH_KEYS = ("divorce", "distress_stack")


def _old_name_parts(owner: str) -> tuple[str, str]:
    """The parser exactly as it was before the fix: every name read SURNAME-FIRST."""
    o = re.split(r"[;]|<br\s*/?>", owner or "", maxsplit=1)[0]
    o = re.sub(r"[^A-Za-z, ]", " ", o).upper()
    o = re.sub(r"\s+", " ", o).strip()
    if not o:
        return "", ""
    if "," in o:
        a, b = o.split(",", 1)
        return a.strip(), (b.strip().split(" ")[0] if b.strip() else "")
    toks = o.split(" ")
    return toks[0], (toks[1] if len(toks) > 1 else "")


def needs_reset(li) -> bool:
    """True when this lead's stamp came from a search for a different person
    than the one the (fixed) parser now reads. Entity-looking owners are left
    alone: a company cannot be a divorce party, so their stamp stands."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    if not raw.get("divorce"):
        return False
    if li.state != "SC" or (li.county or "").strip() not in _COUNTY_CODE:
        return False
    owner = li.owner_name or ""
    if is_entity(owner):
        return False
    return _old_name_parts(owner) != _name_parts(owner)


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    targets: list = []
    keys: list = []
    before: list[dict] = []
    scanned = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        if rec.get("state") != "SC":  # cheap pre-filter; needs_reset() checks this too
            continue
        li = Listing.model_construct(
            **{k: rec.get(k) for k in _IDENTITY_FIELDS}, source=rec.get("source"),
            owner_name=rec.get("owner_name"),
            raw=rec.get("raw") if isinstance(rec.get("raw"), dict) else {})
        if not needs_reset(li):
            continue
        targets.append(li)
        keys.append(_dedupe_key(li))
        before.append(copy.deepcopy({k: li.raw.get(k) for k in _RAW_WATCH_KEYS}))

    hits = sum(1 for li in targets if li.raw["divorce"].get("case_count"))
    by_src = Counter(li.source for li in targets)
    print(f"board rows: {scanned:,}")
    print(f"stamps searched with the wrong name order: {len(targets):,} ({hits} of them recorded hits)")
    for src, c in by_src.most_common(10):
        print(f"  {c:6,}  {src}")
    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply.")
        return 0

    for li in targets:
        li.raw.pop("divorce", None)
        ds = li.raw.get("distress_stack")
        if isinstance(ds, dict) and isinstance(ds.get("categories"), list):
            ds["categories"] = [c for c in ds["categories"] if c != "divorce"]

    key_counts: dict = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1
    patches: dict = {}
    for li, key, b4 in zip(targets, keys, before):
        after = {k: li.raw.get(k) for k in _RAW_WATCH_KEYS}
        changed = {k: v for k, v in after.items() if v != b4.get(k)}
        if not changed or key is None or key_counts.get(key, 0) > 1:
            continue
        patches[key] = {"raw": changed}

    if not patches:
        print("\nnothing to clear (0 of the targets had a safely-identified, unique board row).")
        return 0

    with board_lock(REPO, owner="reset_divorce_wrong_order", wait=3600, poll=10):
        result = patch_existing_rows(
            patches, {"reset_divorce_wrong_order": {"cleared": len(patches), "hits_cleared": hits}},
            docs_dir=docs)
    print(f"cleared {result.get('applied', 0):,} stamps ({hits} hits); board rows scanned: {scanned:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
