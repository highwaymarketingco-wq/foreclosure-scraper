#!/usr/bin/env python3
"""One-time backfill: stamp raw['lien_priority'] for board rows whose county was just wired into
rod/enrich.py's VENDORS today (2026-12-21) -- SC Pickens/Horry (rod/acclaim_names.py) and SC
Spartanburg (rod/sc_lookup.py), source-hunt finds documented in
docs/reports/source_hunt_2026-12-21.md and docs/HANDOFF.md items 144/145.

WHY A STANDALONE SCRIPT, NOT main.py's ROD_ENRICH_ON=1 or a VENDORS-wide gate flip (owner
decision, 2026-12-21): the full main.py pipeline hasn't had a complete run since October, so
flipping that flag lands nothing today regardless; it would also re-attempt the 4 vendors
(CCHS/Aumentum/Cott/Kofile) already confirmed broken in June, burning time on counties this
backfill does not touch. This runs ONLY the three newly-wired (state, county) pairs, against
rows that already satisfy lien_priority's own applies= gate (`has_rod`: raw['rod'] or
raw['liens'] already true -- `enrichment_generic_rod.py` already covers these three counties
for its own rod_chain purpose) but have no raw['lien_priority'] yet, because VENDORS simply
never had them registered until today.

TRUNCATION, NOT A FALSE NEGATIVE. `vendor.search_by_name()` (what rod/enrich.py's own
enrich_one() calls) wraps rod/sc_chain.run_search() internally, which throws away the
`truncated` flag run_search_status() exposes -- the exact blind spot this session's
check_search_reply() fix (HANDOFF item 144) was found through. This script calls
run_search_status() directly instead, specifically so a too-broad query (a bare surname, a
common institutional name) is skipped as NOT SEARCHED rather than silently written as "zero
liens found": only a genuine status=="ok", truncated=False result ever writes
raw['lien_priority']. Re-running this script later will retry every skipped row (truncated,
walled, error, no resolvable owner name) exactly because nothing was written for them -- that
is the intended behavior, not a bug.

One shared PoliteSession + Searcher per (state, county) (not one per row, unlike a fresh
run_search_status() call each time) so the register's disclaimer/form handshake happens once
per county, not once per row; PoliteSession's own per-host pacing (sc_polite.py) still applies
across every request either way.

    python scripts/backfill_rod_lien_priority.py --dry-run
    scripts/with_board_lock.sh rod_lien_priority_backfill --wait 1800 -- \\
        python scripts/backfill_rod_lien_priority.py
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.rod import acclaim_names, sc_lookup  # noqa: E402
from foreclosure_scraper.rod.enrich import _owner_name  # noqa: E402
from foreclosure_scraper.rod.models import DOC_BUCKETS, normalize_doc_type  # noqa: E402
from foreclosure_scraper.rod.priority import compute_priority  # noqa: E402
from foreclosure_scraper.rod.sc_chain import LookupBudget, RodWalled, _dedupe, mark_walled, owner_query, walled_reason  # noqa: E402
from foreclosure_scraper.rod.sc_polite import PoliteSession  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

#: (state, county) -> vendor module, max_docs. Kept separate from rod/enrich.py's own VENDORS
#: (which also carries every pre-existing CCHS/Aumentum/Cott/Kofile/Gates entry this backfill
#: is not meant to touch) so a future county added there doesn't silently get swept in here too.
TARGETS: dict[tuple[str, str], object] = {
    ("SC", "Pickens"): acclaim_names,
    ("SC", "Horry"): acclaim_names,
    ("SC", "Spartanburg"): sc_lookup,
}
MAX_DOCS = 30


def _has_rod(raw: dict) -> bool:
    return bool(raw.get("rod") or raw.get("liens"))


def _candidates(docs_dir: Path) -> dict[tuple[str, str], list[tuple[str, Listing]]]:
    """ONE pass over the whole board (iter_board_rows(), never load_board()) collecting every
    row for each target county that already satisfies lien_priority's has_rod gate and has no
    existing raw['lien_priority'] (never clobber one that landed some other way)."""
    want = {c.lower() for (_, c) in TARGETS}
    out: dict[tuple[str, str], list[tuple[str, Listing]]] = {k: [] for k in TARGETS}
    by_lower = {county.lower(): county for (_state, county) in TARGETS}
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        state = str(rec.get("state") or "").upper()
        if state != "SC":
            continue
        c = str(rec.get("county") or "").replace(" County", "").strip()
        if c.lower() not in want:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if not _has_rod(raw):
            continue
        if isinstance(raw.get("lien_priority"), dict):
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS if k in rec})
        li.raw = dict(raw)
        li.county, li.state = by_lower[c.lower()], state
        out[(state, by_lower[c.lower()])].append((li.dedupe_key(), li))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--counties", nargs="*", default=None,
                    help="subset of 'STATE:County' pairs to run, e.g. SC:Pickens (default: all 3)")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    if args.counties:
        want = set()
        for pair in args.counties:
            st, _, co = pair.partition(":")
            want.add((st.upper(), co))
        targets = {k: v for k, v in TARGETS.items() if k in want}
    else:
        targets = TARGETS

    print(f"scanning board once for {len(targets)} counties...")
    t_scan = time.time()
    rows_by_target = _candidates(docs_dir)
    print(f"board scan done in {round(time.time() - t_scan, 1)}s: "
          f"{ {k: len(v) for k, v in rows_by_target.items() if k in targets} }")

    checked_at = datetime.now(timezone.utc).isoformat()
    all_patches: dict[str, dict] = {}
    totals = {"stamped": 0, "truncated": 0, "walled": 0, "error": 0, "noname": 0, "no_owner": 0}

    for (state, county), vendor in targets.items():
        cands = rows_by_target[(state, county)]
        if not cands:
            print(f"{state} {county}: 0 eligible rows, skipping")
            continue
        budget = LookupBudget(cap=len(cands) + 10)   # unshared, sized to this one run, not the
                                                      # scheduled pass's 30/day default
        t0 = time.time()
        session = PoliteSession()
        searcher = vendor.make_searcher(state, county, session=session)
        c_totals = {"stamped": 0, "truncated": 0, "walled": 0, "error": 0, "noname": 0, "no_owner": 0}
        for key, li in cands:
            name = _owner_name(li)
            if not name:
                c_totals["no_owner"] += 1
                continue
            q = owner_query(name)
            if q is None:
                c_totals["noname"] += 1
                continue
            why = walled_reason(state, county)
            if why:
                c_totals["walled"] += 1
                continue
            if not budget.take(state, county):
                c_totals["error"] += 1  # should not happen: cap sized to len(cands)+10
                continue
            try:
                raw_docs = searcher(q, "both", None)
            except RodWalled as w:
                mark_walled(state, county, w.reason)
                c_totals["walled"] += 1
                continue
            except Exception as exc:  # noqa: BLE001 - one row never stops the backfill
                c_totals["error"] += 1
                if c_totals["error"] <= 3:
                    print(f"  {county} {name!r}: EXC {type(exc).__name__}: {str(exc)[:120]}")
                continue
            if bool(getattr(raw_docs, "truncated", False)):
                c_totals["truncated"] += 1
                continue
            docs = _dedupe(list(raw_docs))
            docs.sort(key=lambda d: d.recorded_date or datetime.min, reverse=True)
            docs = docs[:MAX_DOCS]

            pos = compute_priority(docs, state=state)
            li.raw["rod_docs"] = [d.to_dict() for d in docs]
            li.raw["lien_priority"] = pos.to_dict()
            nod_docs = [d for d in docs if DOC_BUCKETS.get(normalize_doc_type(d.doc_type))
                       in ("notice_of_default", "notice_of_sale", "lis_pendens")]
            if nod_docs:
                nod_docs.sort(key=lambda d: d.recorded_date or datetime.min, reverse=True)
                li.raw["nod"] = {
                    "found": True,
                    "type": DOC_BUCKETS.get(normalize_doc_type(nod_docs[0].doc_type), "unknown"),
                    "recorded_date": nod_docs[0].recorded_date.isoformat() if nod_docs[0].recorded_date else None,
                    "book_page": f"{nod_docs[0].book or '?'}/{nod_docs[0].page or '?'}",
                    "instrument_no": nod_docs[0].instrument_no,
                    "all_count": len(nod_docs),
                    "checked_at": checked_at,
                }
            all_patches[key] = {"raw": li.raw}
            c_totals["stamped"] += 1

        for k, v in c_totals.items():
            totals[k] += v
        print(f"{state} {county}: rows_eligible={len(cands)} {c_totals} "
              f"elapsed={round(time.time() - t0, 1)}s")

    print(f"\npatches staged: {len(all_patches)}")
    print(f"totals: {totals}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0

    if not all_patches:
        print("nothing to write.")
        return 0

    with board_lock(REPO, owner="rod_lien_priority_backfill", wait=7200, poll=15):
        wstats = patch_existing_rows(all_patches, {"rod_lien_priority_backfill": len(all_patches)},
                                     docs_dir=docs_dir)
        print("patch_existing_rows:", wstats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
