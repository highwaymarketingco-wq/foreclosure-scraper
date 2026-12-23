#!/usr/bin/env python3
"""One batch of the Columbus NC strict deed-chain backfill: owner directive 2026-12-23,
following the real 30-row trial's 44% namesake-mismatch finding -- a ROD name-index result may
only be WRITTEN to a row's raw['rod_chain'] when rod.strict_binding.gate_chain_binding() accepts
it (book/page or sale-date corroborated by the row's own gis/county record, or a strict
first+middle+suffix name match AND the instrument's own description naming this parcel).
Everything the gate rejects goes to logs/columbus_rod_chain_strict_candidates.jsonl only --
never to the board.

Scope note (checked 2026-12-22 against the live board): the coordinator's proposed scope,
"rows that already have gis.last_sale or an existing county deed reference," is EMPTY for
Columbus right now -- 0 of 2,743 eligible rows have either field, because these are today's
fresh bulk-import rows and no enricher has touched them yet. A direct NC OneMap county_deed_ref
probe against 8 real Columbus parcels from the trial also returned None for all 8: the state
GIS layer does not carry a usable deed book/date for this county, so the live fetch
enrich_rod_chain() already attempts per-row (see enrichment_rod_chain.py's _needs_deed_ref) is
not a source of book_page/sale_date binding here either. This run therefore uses the ORIGINAL
eligible population (Columbus NC, real estate, 2+ years delinquent, owner present, no existing
chain), priority-ordered, and leans on the write-time gate rather than a pre-filter: for most
of this population the only path to a stored chain is the strict name+description fallback,
and most results should land in the candidates file, not on the board. That split IS the signal
the coordinator asked this run to produce.

One invocation = one batch (default 25 rows, matching the per-county search-budget cap so one
run never starves mid-batch). Resumable via logs/columbus_rod_chain_strict_state.json; run
repeatedly by scripts/unattended_columbus_rod_chain_strict_loop.sh.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

STATE_PATH = REPO / "logs" / "columbus_rod_chain_strict_state.json"
CANDIDATES_PATH = REPO / "logs" / "columbus_rod_chain_strict_candidates.jsonl"
BOARD_PATH = REPO / "docs" / "listings.json.gz"


def _load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"processed_parcel_ids": [], "tallies": {
        "book_page": 0, "sale_date": 0, "strict_name_and_description": 0,
        "name_only": 0, "contradicted": 0, "unbound": 0, "errors": 0, "walled_counties": [],
    }, "runs": 0, "started_at": datetime.now(timezone.utc).isoformat()}


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, default=str))


def _eligible_rows() -> list[dict]:
    from foreclosure_scraper.board_stream import iter_board_rows
    rows = []
    for row in iter_board_rows(str(BOARD_PATH)):
        raw = row.get("raw") or {}
        if row.get("state") != "NC" or row.get("county") != "Columbus":
            continue
        if raw.get("tax_record_type") != "R":
            continue
        owner = row.get("owner_name")
        if not owner:
            continue
        if raw.get("rod_chain") or raw.get("deed_chain"):
            continue
        ty = raw.get("two_year_delinquent") or {}
        years = ty.get("years") if isinstance(ty, dict) else None
        if years is None:
            nc_tax = raw.get("nc_columbus_tax") or {}
            years = nc_tax.get("years_delinquent") if isinstance(nc_tax, dict) else None
        is_2yr = bool(ty.get("is_two_year_plus")) if isinstance(ty, dict) else False
        is_2yr = is_2yr or (isinstance(years, (int, float)) and years >= 2)
        if not is_2yr:
            continue
        rows.append(row)
        row["_years"] = years if isinstance(years, (int, float)) else 2
        row["_is_estate"] = "ESTATE" in owner.upper() or "HEIR" in owner.upper()

    def sort_key(r):
        if r["_is_estate"]:
            tier = 2
        elif r["_years"] >= 5:
            tier = 0
        else:
            tier = 1
        return (tier, -r["_years"])

    rows.sort(key=sort_key)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch-size", type=int, default=25)
    ap.add_argument("--dry-run", action="store_true", help="compute the batch, skip board writes")
    args = ap.parse_args()

    os.environ["FORECLOSURE_ROD_CHAIN"] = "1"
    os.environ["FORECLOSURE_NC_LOOKUP_ROD"] = "1"
    os.environ["NC_ROD_MAX_LOOKUPS_PER_COUNTY"] = str(args.batch_size + 5)
    os.environ["FORECLOSURE_ROD_CHAIN_DEPTH"] = "3"

    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.enrichment_rod_chain import enrich_rod_chain
    from foreclosure_scraper.rod.strict_binding import gate_chain_binding
    from foreclosure_scraper.web_artifact import (
        BoardChangedSinceLoad, BoardLockBusy, board_lock, patch_existing_rows,
    )

    state = _load_state()
    done = set(state["processed_parcel_ids"])
    eligible = _eligible_rows()
    pending = [r for r in eligible if r.get("parcel_id") not in done]
    print(json.dumps({"eligible_total": len(eligible), "already_processed": len(done),
                       "remaining_unprocessed": len(pending)}))
    if not pending:
        print(json.dumps({"batch": 0, "done": True, "reason": "no_remaining_rows"}))
        return 0

    batch = pending[: args.batch_size]
    listings = [Listing.model_construct(**{k: v for k, v in r.items() if not k.startswith("_")})
                for r in batch]
    by_pid = {r["parcel_id"]: r for r in batch}
    for li in listings:
        li.raw = dict(by_pid[li.parcel_id].get("raw") or {})

    stats = asyncio.run(enrich_rod_chain(listings))

    tally = {"book_page": 0, "sale_date": 0, "strict_name_and_description": 0,
              "name_only": 0, "contradicted": 0, "unbound": 0, "errors": stats.get("errors", 0),
              "walled_counties": stats.get("walled_counties", [])}
    patches: dict[str, dict] = {}
    candidates = []
    for li in listings:
        rc = (li.raw or {}).get("rod_chain")
        if not isinstance(rc, dict):
            continue
        binding = rc.get("binding")
        last_deed = rc.get("last_deed")
        store, reason = gate_chain_binding(binding, li, last_deed)
        tally[reason] = tally.get(reason, 0) + 1
        if store:
            patches[li.dedupe_key()] = {"raw": {"rod_chain": rc}}
        else:
            candidates.append({
                "parcel_id": li.parcel_id, "owner_name": li.owner_name,
                "county": li.county, "state": li.state,
                "matched_grantor": (last_deed or {}).get("grantor"),
                "matched_grantee": (last_deed or {}).get("grantee"),
                "binding_status": reason, "checked_at": datetime.now(timezone.utc).isoformat(),
            })

    if candidates and not args.dry_run:
        CANDIDATES_PATH.parent.mkdir(parents=True, exist_ok=True)
        with CANDIDATES_PATH.open("a") as f:
            for c in candidates:
                f.write(json.dumps(c, default=str) + "\n")

    applied = 0
    if patches and not args.dry_run:
        _ATTEMPTS = 8
        for attempt in range(_ATTEMPTS):
            try:
                with board_lock(REPO, owner="columbus_rod_chain_strict", wait=600, poll=10):
                    pstats = patch_existing_rows(
                        patches, {"columbus_rod_chain_strict_batch": len(patches)}, docs_dir=REPO / "docs")
                applied = pstats.get("applied", 0)
                break
            except (BoardLockBusy, BoardChangedSinceLoad) as exc:
                if attempt == _ATTEMPTS - 1:
                    raise
                time.sleep(5)

    if not args.dry_run:
        state["processed_parcel_ids"] = list(done | {li.parcel_id for li in listings})
        for k in ("book_page", "sale_date", "strict_name_and_description", "name_only",
                  "contradicted", "unbound", "errors"):
            state["tallies"][k] = state["tallies"].get(k, 0) + tally.get(k, 0)
        state["tallies"]["walled_counties"] = sorted(
            set(state["tallies"].get("walled_counties", [])) | set(tally.get("walled_counties", [])))
        state["runs"] = state.get("runs", 0) + 1
        state["last_run_at"] = datetime.now(timezone.utc).isoformat()
        _save_state(state)

    bound = tally["book_page"] + tally["sale_date"] + tally["strict_name_and_description"]
    rejected = tally["name_only"] + tally["contradicted"] + tally["unbound"]
    print(json.dumps({
        "batch_size": len(listings), "bound": bound, "rejected": rejected,
        "tally": tally, "applied_to_board": applied, "candidates_written": len(candidates),
        "cumulative_processed": len(state["processed_parcel_ids"]) if not args.dry_run else None,
        "cumulative_bound": sum(state["tallies"].get(k, 0) for k in
                                 ("book_page", "sale_date", "strict_name_and_description")) if not args.dry_run else None,
        "cumulative_rejected": sum(state["tallies"].get(k, 0) for k in
                                    ("name_only", "contradicted", "unbound")) if not args.dry_run else None,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
