#!/usr/bin/env python3
"""One-time backfill: land the new CCHS classic-ASP Vital Records marriage sweep
(rod/county_sweeps.CchsVitalMarriageReader, enrichment_county_lien_sweep.SWEEP_COUNTIES, built
2026-12-15) onto the already-published board.

WHY. The marriage_license gap list named five NC counties whose register platform happens to be
Courthouse Computer Systems classic ASP -- Surry (self-hosted) and Burke (us5-hosted) were the two
actually assigned here; Scotland and Granville turned out to be on a DIFFERENT vendor (Cott
eSearch v4) with no Vital Records module at all (see docs/HANDOFF.md), and Durham's Tyler
Self-Service platform gates marriage records behind a login the deed side does not need (also
documented there) -- neither is fixed by this script. LIVE-VERIFIED 2026-12-15 on Surry and Burke:
the SAME vendor platform CchsClassicReader already sweeps for land records also runs a separate
Vital Records tab (vitalrecordssearch.asp / vitalrecordsservice.asp) with a blank-name,
VitalType=MARRIAGES, PartyFilter=3 ('Either' applicant) search -- no login, no CAPTCHA, no
guest-result cap, plain httpx (no TLS impersonation needed, unlike the land-records
SearchService.asp call on some hosted tenants). Built as CchsVitalMarriageReader, the same
county-wide-sweep architecture already serving Beaufort's/Watauga's CCS LRSearch Marriages index
and Johnston's Tyler EagleWeb one.

SCOPE OF THIS RUN: registered broadly (all 28 CCHS-classic counties -- Orange, Stanly, Surry, and
every HOSTED_CCHS tenant), not just the two assigned, because the fix is the SAME generic reader
either way and enrichment_county_lien_sweep.SWEEP_COUNTIES' per-county try/except already makes a
county with no Vital Records tab a safe, silent "not stamped" rather than a batch failure --
costing nothing to leave registered. This backfill touches every one of them in one run so the
other ~18 counties currently misclassified "no source known" or "walled (bot check)" in the gap
matrix (their register was never checked for this second, separate tab) get a real
answer -- found, no_match, or genuinely not-stamped -- instead of staying stale. See
CchsVitalMarriageReader's own docstring for exactly which counties are unconfirmed.

enrich_county_lien_sweep() is ALREADY internally scoped (SWEEP_COUNTIES keys by (state, county))
and already idempotent for marriage (a licence found by another source is never overwritten by a
later no_match). Calling it also re-runs each county's existing "lien" Job (raw['rod_lien_sweep'])
-- expected, not a side effect to avoid: that stamp is deliberately "rewritten every run" by
design (see enrichment_county_lien_sweep.py's own docstring), the same call every normal pipeline
run already makes, just with one more Job this time. This script's own pre-filter (state=="NC",
county in CCHS_COUNTIES, owner present) avoids materializing the other ~900K board rows into
Listing objects, via the same board_stream.iter_board_rows() + patch_existing_rows() pattern every
backfill this project uses (never load_board()/write_artifact() at this board's size).

    python scripts/backfill_cchs_vital_marriage_license.py --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_cchs_vital_marriage_license.py
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_county_lien_sweep import enrich_county_lien_sweep  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.rod import nc_cchs_classic as _C  # noqa: E402
from foreclosure_scraper.rod.county_sweeps import HOSTED_CCHS  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

#: _APPEND_SIG_FIELDS does not carry owner_name (it's an identity-signature tuple, not a full
#: field list) -- enrich_county_lien_sweep()'s per-row owner lookup needs it.
_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "owner_name")
CCHS_COUNTIES = frozenset(_C.COUNTIES) | frozenset(HOSTED_CCHS)


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect_candidates(docs: Path) -> tuple[dict[str, Listing], int, dict[str, int]]:
    """{dedupe_key: light_listing} of every row in a CCHS-classic county with a usable owner name,
    + total rows streamed + a per-county candidate count. Re-sweeps every owner-bearing row each
    run (same choice backfill_johnston_marriage_license.py made, same reasoning: the sweep itself
    is cheap once cached, and a narrower cached window's 'no_match' should not permanently block a
    wider one from ever re-checking)."""
    cands: dict[str, Listing] = {}
    per_county: dict[str, int] = {}
    total = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        total += 1
        if str(rec.get("state") or "").upper() != "NC":
            continue
        county = (rec.get("county") or "").replace(" County", "").strip()
        if county not in CCHS_COUNTIES:
            continue
        owner = rec.get("owner_name") or rec.get("defendant")
        if not owner:
            continue
        li = _light(rec)
        li.owner_name = owner           # enrich_county_lien_sweep() reads li.owner_name specifically
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        cands[key] = li
        per_county[county] = per_county.get(county, 0) + 1
    return cands, total, per_county


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    lock = (contextlib.nullcontext() if args.dry_run
             else board_lock(REPO, owner="cchs_vital_marriage_backfill", wait=900.0))
    with lock:
        candidates, total_rows, per_county = _collect_candidates(docs)
        print(f"board rows streamed: {total_rows:,}")
        print(f"CCHS-classic county candidates (owner present): {len(candidates):,}")
        for county, n in sorted(per_county.items(), key=lambda kv: -kv[1]):
            print(f"  {county}: {n:,}")

        if not candidates:
            print("\nnothing to do.")
            return 0

        before = {key: (li.raw.get("marriage_license") if isinstance(li.raw, dict) else None)
                 for key, li in candidates.items()}

        print("\n=== running the REAL enrich_county_lien_sweep() against the live registers "
              "(lien + marriage jobs for every candidate county) ===")
        stats = asyncio.run(enrich_county_lien_sweep(list(candidates.values())))
        print(f"\nstats: {stats}")

        patches: dict[str, dict] = {}
        for key, li in candidates.items():
            after = li.raw.get("marriage_license") if isinstance(li.raw, dict) else None
            if after is not None and after != before[key]:
                patches[key] = {"raw": {"marriage_license": after}}

        found = sum(1 for p in patches.values() if p["raw"]["marriage_license"].get("status") in ("found", "possible"))
        no_match = sum(1 for p in patches.values() if p["raw"]["marriage_license"].get("status") == "no_match")
        print(f"\npatches staged: {len(patches):,} (found/possible: {found:,}, no_match: {no_match:,})")

        if args.dry_run:
            print("\nDRY RUN -- nothing written. (enrich_county_lien_sweep() above still hits "
                  "the real live registers, including each county's own lien Job -- this module "
                  "has no network-free dry-run mode; --dry-run here only controls whether the "
                  "result is WRITTEN to the board.)")
            return 0
        if not patches:
            print("\nnothing to patch this run.")
            return 0

        size_state = board_patch_size_state(docs)
        _allow_large = os.environ.get("BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
        if not size_state["ok"] and not _allow_large:
            print(f"\nREFUSING: {size_state['reason']}. Re-run with BOARD_PATCH_ALLOW_LARGE=1 "
                  f"under supervision.")
            return 1

        pstats = patch_existing_rows(
            patches, {"backfill_cchs_vital_marriage_license": stats}, docs_dir=docs)
        print(f"\npatch result: {pstats}")
        print(f"patched {pstats['applied']}/{len(patches)} rows "
              f"(existing board: {pstats['existing']:,})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
