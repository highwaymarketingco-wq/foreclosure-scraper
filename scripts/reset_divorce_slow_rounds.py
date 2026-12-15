#!/usr/bin/env python3
"""Clear 'no divorce' stamps written by the old enricher during slow-portal rounds.

Found 2026-09-20: before ed15f11 (2026-09-18 12:16 EDT = 16:16 UTC) a failed
FCCMS search (timeout / 5xx) was stamped raw['divorce'] case_count 0, so an
unsearched lead read as "checked, no divorce". The old code only mis-stamped
while the portal was struggling, and a struggling portal leaves a signature:
tiny rounds. A healthy round stamped 200-1,300 leads; the overnight slow rounds
stamped 40-110. Re-searching a random sample of pre-fix person-owned negatives
found 0 of 112 hits for the healthy 9/17 stamps but 2 of 100 for 9/18, and both
hits sat in small rounds (51 and 75 leads).

Selects SC core-county, person-owned leads whose stamp says case_count 0 and whose
round (identical fetched_at across the board) is small and pre-fix, removes the
stamp, and leaves them in the never-checked pool for backfill_sc_divorce.py.
Positives are never touched. --dry-run (default) streams the board and only counts.

REWRITTEN 2026-12-14: --apply used to start with `rows = load_board(REPO / "docs")`
-- the same full-board materialization the backfill_sc_divorce.py rewrite this same
day fixed (see that script's docstring for the board-size numbers this risks).
Confirmed live against the real board (2026-12-14) that this script's target
population is NOT moot despite its narrow pre-fix date window: the 28 remaining
person-owned negatives from small rounds sort behind the huge still-never-checked
backlog in backfill_sc_divorce.py's own ordering (never-fetched always beats a
merely-stale-but-previously-fetched lead), so without this reset they could sit
unrefreshed indefinitely rather than being naturally caught by the normal 30-day
staleness window. in_scope()/suspect_rounds()/is_suspect() (and _dry_run(), which
was already streaming) are unchanged. --apply is now two small streaming passes
instead of one full-board load: pass 1 builds `sizes`, a tiny Counter keyed by
timestamp (not retained rows) -- needed because suspect_rounds() must see every
in-scope row's fetched_at before it can decide which rounds were small, so this
can't collapse to one pass the way reset_divorce_wrong_order.py's pure per-row
predicate could. Pass 2 re-streams and builds a Listing only for a row that
already passes is_suspect() against that Counter -- bounded by the match count
(28 on the real board), never by board size. The patch for each cleared row
carries its FULL, real distress_stack (not a slim copy): the clear mutates
['categories'] in place, and patch_existing_rows() merges raw only one level
deep, so a partial dict there would silently destroy sibling fields (tier/score/
stack/signals).

    python scripts/reset_divorce_slow_rounds.py            # count only
    python scripts/reset_divorce_slow_rounds.py --apply
"""
from __future__ import annotations

import argparse
import copy
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_sc_divorce import _COUNTY_CODE  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import is_entity  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")
_RAW_WATCH_KEYS = ("divorce", "distress_stack")

WINDOW_FROM = "2026-09-01"           # older stamps are past the 30-day refresh anyway
FIX_TS = "2026-09-18T16:16"          # ed15f11 committed 12:16 EDT: failed searches stop stamping
SMALL_ROUND_MAX = 120                # healthy rounds were 200-1,300 stamped leads


def in_scope(state, county, owner, divorce) -> bool:
    """A stamped SC core-county lead with an owner (person or company)."""
    return bool(divorce) and state == "SC" and (county or "").strip() in _COUNTY_CODE and bool(owner)


def suspect_rounds(round_sizes: dict[str, int]) -> set[str]:
    """fetched_at values that are small rounds written before the fix."""
    return {ts for ts, n in round_sizes.items()
            if WINDOW_FROM <= ts[:16] < FIX_TS and n <= SMALL_ROUND_MAX}


def is_suspect(state, county, owner, divorce, rounds: set[str]) -> bool:
    """A person-owned negative stamped in a suspect round. Positives and company
    names are left alone: a hit is a real case, a company is not a divorce party."""
    if not in_scope(state, county, owner, divorce):
        return False
    if divorce.get("case_count") != 0 or is_entity(owner):
        return False
    return divorce.get("fetched_at") in rounds


def _dry_run() -> int:
    from foreclosure_scraper.board_stream import iter_board_rows
    sizes: Counter = Counter()
    stamped = []
    for r in iter_board_rows():
        d = (r.get("raw") or {}).get("divorce")
        if in_scope(r.get("state"), r.get("county"), r.get("owner_name"), d):
            sizes[d.get("fetched_at") or ""] += 1
            stamped.append((r.get("state"), r.get("county"), r.get("owner_name"), d, r.get("source")))
    rounds = suspect_rounds(sizes)
    hit = [x for x in stamped if is_suspect(*x[:4], rounds)]
    print(f"suspect rounds: {len(rounds)}  (<= {SMALL_ROUND_MAX} stamped leads, {WINDOW_FROM} .. {FIX_TS} UTC)")
    print(f"person-owned negatives in them: {len(hit):,}")
    for src, c in Counter(str(x[4]) for x in hit).most_common(8):
        print(f"  {c:6,}  {src}")
    print("\nDRY RUN — nothing written. Re-run with --apply.")
    return 0


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _apply_run() -> int:
    docs = REPO / "docs"
    board_path = docs / "listings.json.gz"

    # Pass 1: a tiny Counter keyed by timestamp (never retained rows) -- suspect_rounds()
    # must see every in-scope row's fetched_at before it can decide which rounds were
    # small, so this can't collapse into pass 2 the way a pure per-row predicate could.
    sizes: Counter = Counter()
    scanned = 0
    for r in iter_board_rows(board_path):
        scanned += 1
        d = (r.get("raw") or {}).get("divorce")
        if in_scope(r.get("state"), r.get("county"), r.get("owner_name"), d):
            sizes[d.get("fetched_at") or ""] += 1
    rounds = suspect_rounds(sizes)

    # Pass 2: build a Listing only for a row that already passes is_suspect() against
    # that Counter -- bounded by the match count, never by board size.
    targets: list = []
    keys: list = []
    before: list[dict] = []
    for r in iter_board_rows(board_path):
        d = (r.get("raw") or {}).get("divorce")
        if not is_suspect(r.get("state"), r.get("county"), r.get("owner_name"), d, rounds):
            continue
        li = Listing.model_construct(
            **{k: r.get(k) for k in _IDENTITY_FIELDS}, source=r.get("source"),
            owner_name=r.get("owner_name"),
            raw=r.get("raw") if isinstance(r.get("raw"), dict) else {})
        targets.append(li)
        keys.append(_dedupe_key(li))
        before.append(copy.deepcopy({k: li.raw.get(k) for k in _RAW_WATCH_KEYS}))

    print(f"board rows: {scanned:,}; suspect rounds: {len(rounds)}; clearing {len(targets):,} negative stamps")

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
        print("nothing to clear (0 of the targets had a safely-identified, unique board row).")
        return 0

    with board_lock(REPO, owner="reset_divorce_slow_rounds", wait=3600, poll=10):
        result = patch_existing_rows(
            patches, {"reset_divorce_slow_rounds": {"cleared": len(patches), "rounds": len(rounds)}},
            docs_dir=docs)
    print(f"cleared {result.get('applied', 0):,} stamps; board rows scanned: {scanned:,}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not args.apply:
        return _dry_run()
    return _apply_run()


if __name__ == "__main__":
    raise SystemExit(main())
