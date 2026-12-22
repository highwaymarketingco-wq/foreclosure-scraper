#!/usr/bin/env python3
"""Generalized lien_priority backfill, one county per invocation, across every ROD_CONFIG
reader (enrichment_generic_rod.py) that is CAPTCHA/login-free and not already handled by
scripts/backfill_rod_lien_priority.py (SC Pickens/Horry/Spartanburg, already done 2026-12-21).

WHY A SEPARATE SCRIPT, NOT A BIGGER TARGETS DICT IN THE ORIGINAL ONE. The original backfill's
three counties all go through rod/sc_chain.py's make_searcher() directly. Every other
ROD_CONFIG reader (59 counties total; see enrichment_generic_rod.ROD_CONFIG) exposes a
higher-level, ALREADY status-aware interface instead: either rod/nc_platform.py's
NcRodPlatform.search_by_name_status_sync(state, county, name, max_docs, index_type)
(every rod/nc_*.py platform's .ADAPTER extends it, one implementation for all of them), or,
for the rest, rod/sc_chain.py's own run_search_status(platform, state, county, name,
make_searcher, max_docs, budget) -- the SAME function the original script's make_searcher()
call ultimately reaches, just called directly with an explicit budget instead of a global
one. Both are plain synchronous functions; nothing here uses asyncio.

GOTCHA FOUND BUILDING THIS: rod/nc_platform.py's own ASYNC search_by_name_status wrapper
calls self.search_by_name_status_sync(state, county, name, max_docs, index_type) -- 5
positional args. rod/sc_countyfusion.py's CountyFusion subclass overrides
search_by_name_status_sync(self, state, county, name, max_docs=80) and drops index_type,
so calling the inherited ASYNC wrapper on a CountyFusion instance raises a TypeError
(confirmed live against Sumter 2026-12-21). Calling search_by_name_status_sync directly, as
this script does, never goes through that broken wrapper, so it is unaffected either way --
noted here because it is a real, pre-existing bug in that file, not a sweep-script issue.

EXCLUDED, deliberately:
  - SC Pickens/Horry/Spartanburg: already landed (scripts/backfill_rod_lien_priority.py).
  - Wake, Brunswick, Charleston NC/SC: owner directive 2026-12-21 (Hermes lane or login-gated;
    not in ROD_CONFIG as of this writing, so they would never appear in TARGETS anyway, but
    named here in case that changes).
  - 4 counties whose reader has no search_by_name_status and no ADAPTER (publicsearch/
    Greenville, anderson_acpass_rod/Anderson, greenwood_docsearch/Greenwood,
    sc_recordroom/Union): each needs its own make_searcher()/socket wiring, same shape as the
    original script but not uniform across all four. Combined live yield when checked
    2026-12-21 was 20 rows (Greenville 0, Anderson 5, Union 7, Greenwood 8) -- too small to
    justify four bespoke integrations today; see docs/reports/source_hunt_2026-12-21.md.

PER-COUNTY LOOKUP CAP. Every platform here enforces its own per-run cap via an env var
(NC_ROD_MAX_LOOKUPS_PER_COUNTY / SC_ROD_MAX_LOOKUPS_PER_COUNTY / a platform-specific cap_env
such as FORECLOSURE_NC_LRSEARCH_ROD_MAX), default 30, meant for the SCHEDULED pass, not a
one-time backfill. _raise_caps() below sets every one of those env vars to this county's own
eligible-row count before the loop starts (same reasoning the original script's
LookupBudget(cap=len(cands)+10) used).

ONE COUNTY PER INVOCATION, board lock only around that county's save -- see
scripts/rod_lien_priority_sweep_loop.sh for the detached, resumable loop (pidfile, log, stop
file, expiry) that calls this repeatedly. Each invocation re-scans the whole board (as the
board-wide backfills in this repo already do), so a killed run loses at most one in-flight
county, nothing more: idempotent and stateless by construction.

    python scripts/backfill_rod_lien_priority_sweep.py --list
    python scripts/backfill_rod_lien_priority_sweep.py --dry-run
    python scripts/backfill_rod_lien_priority_sweep.py --county NC:Durham
    python scripts/backfill_rod_lien_priority_sweep.py              # auto-picks the highest-
                                                                      # eligible remaining county
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_generic_rod import ROD_CONFIG  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.rod.enrich import _owner_name  # noqa: E402
from foreclosure_scraper.rod.models import DOC_BUCKETS, normalize_doc_type  # noqa: E402
from foreclosure_scraper.rod.priority import compute_priority  # noqa: E402
from foreclosure_scraper.rod.sc_chain import LookupBudget, run_search_status  # noqa: E402
from foreclosure_scraper.rod.sc_polite import PoliteSession  # noqa: E402
from rod_host_lock import rod_host_lock  # noqa: E402
import rod_sweep_state as sweep_state  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

STATE_PATH = REPO / "var" / "rod_lien_priority_sweep_state.json"

#: already landed by scripts/backfill_rod_lien_priority.py, 2026-12-21.
_ALREADY_DONE = {("SC", "Pickens"), ("SC", "Horry"), ("SC", "Spartanburg")}
#: owner directive 2026-12-21: Hermes lane or login-gated, skip regardless of ROD_CONFIG.
#: NC Stanly added 2026-12-22: Hermes's probe (docs/reports/2026-12-22_nc_cchs_classic_probe.md)
#: found it moved off the self-hosted 72.15.246.186 this reader still points at -- every
#: lookup there is now a ~77s ConnectTimeout (confirmed live: 17 straight timeouts, zero
#: progress, before this was caught), not a wall this sweep's own cooldown logic would ever
#: see in time to help. It needs the browser-minted-token loop Hermes is building; the
#: raw['rod'] backfill (backfill_rod_generic_boardwide.py) made the same call via
#: RESTRICTED_COUNTIES, restricting nc_cchs_classic to Surry only.
#: NC Orange added 2026-12-22: its origin has been returning 525 to Hermes's lane since about
#: 01:30 EST -- a HARD exclusion (not the 24h county_cooldown a zero-progress pass gets) since
#: the owner wants it off both loops entirely until Hermes's report says it is back, not just
#: for a day. Remove this line once that report lands.
_EXCLUDED = {("NC", "Wake"), ("NC", "Brunswick"), ("SC", "Charleston"), ("NC", "Stanly"),
             ("NC", "Orange")}
#: no search_by_name_status_sync/ADAPTER/PLATFORM+make_searcher -- needs bespoke wiring, deferred.
_NO_STATUS_FN = {"publicsearch", "anderson_acpass_rod", "greenwood_docsearch", "sc_recordroom"}
#: ROD_CONFIG names an older wrapper module with no ADAPTER/make_searcher of its own; the
#: wrapper's own search_by_name_status() (rod/cott.py) just delegates to this module's ADAPTER
#: for the same county, so call that ADAPTER directly instead of adding a 4th dispatch path.
_MODULE_OVERRIDE = {("NC", "Polk"): "nc_cott_v4"}
#: Whole-family exclusion, by vendor module name (cfg[0]/_MODULE_OVERRIDE), for when a family
#: moves off this Mac's loops entirely -- e.g. nc_lookup to VM3, so this sweep stops hitting
#: its host at the same time the generic_boardwide driver's own Mac loop does (both must drop
#: a migrated family in the same step: see docs/HANDOFF.md item 146 / the raw['rod']-on-VM3
#: plan). Empty by default; a county-specific problem still belongs in _EXCLUDED above.
#: nc_lookup's planned move to VM3 was tried and rolled back 2026-12-22: a dry-run there hung
#: indefinitely 3 times running (asyncio parked in epoll_wait, zero progress, no exception --
#: not the 3-consecutive-error pattern below, which needs one to fire), while a plain curl
#: from VM3 to the same host answered instantly, so the host itself is reachable and this is
#: VM3/driver-specific, not a reason to leave nc_lookup off the Mac. It stays here.
_EXCLUDED_MODULES: set[str] = set()

MAX_DOCS = 30


def _load_module(name: str):
    import importlib
    return importlib.import_module(f"foreclosure_scraper.rod.{name}")


def _status_fn(vendor_module, budget: "LookupBudget"):
    """Return (state, county, name, max_docs) -> (docs, status, truncated), purely
    synchronous, however this vendor module exposes it. None if it doesn't (the 4 excluded
    modules). NC-chain family: ADAPTER.search_by_name_status_sync directly (never the async
    wrapper -- see the module docstring's CountyFusion gotcha). Everything else: sc_chain's
    own run_search_status against this vendor's make_searcher(), with an explicit per-county
    budget instead of the shared global one."""
    adapter = getattr(vendor_module, "ADAPTER", None)
    if adapter is not None and hasattr(adapter, "search_by_name_status_sync"):
        return adapter.search_by_name_status_sync
    platform = getattr(vendor_module, "PLATFORM", vendor_module.__name__.rsplit(".", 1)[-1])
    make_searcher = getattr(vendor_module, "make_searcher", None)
    if make_searcher is None:
        return None
    session = PoliteSession()

    def _call(state, county, name, max_docs=MAX_DOCS):
        return run_search_status(platform=platform, state=state, county=county, name=name,
                                 make_searcher=lambda: make_searcher(state, county, session=session),
                                 max_docs=max_docs, budget=budget)
    return _call


def build_targets() -> dict[tuple[str, str], object]:
    """(state, county) -> vendor module, for every ROD_CONFIG county this sweep can run."""
    out: dict[tuple[str, str], object] = {}
    for (state, county), cfg in ROD_CONFIG.items():
        key = (state, county)
        if key in _ALREADY_DONE or key in _EXCLUDED:
            continue
        module_name = _MODULE_OVERRIDE.get(key, cfg[0])
        if module_name in _NO_STATUS_FN or module_name in _EXCLUDED_MODULES:
            continue
        mod = _load_module(module_name)
        if _status_fn(mod, LookupBudget(cap=0)) is None:
            continue
        out[key] = mod
    return out


def _has_rod(raw: dict) -> bool:
    return bool(raw.get("rod") or raw.get("liens"))


def candidates(docs_dir: Path, targets: dict,
               exclude_keys: set[str] | None = None) -> dict[tuple[str, str], list[tuple[str, Listing]]]:
    """ONE pass over the board collecting every row, for every target county, that already
    satisfies lien_priority's has_rod gate and has no raw['lien_priority'] yet. Same contract
    as scripts/backfill_rod_lien_priority.py's _candidates(), generalized to an arbitrary
    (state, county) set instead of 3 hardcoded ones. exclude_keys drops rows already marked
    truncated in rod_sweep_state.py -- they are not re-attempted here, only by a future
    truncated-retry pass, so they must not keep inflating a county's "eligible" count."""
    exclude_keys = exclude_keys or set()
    want: dict[str, set[str]] = {}
    by_lower: dict[str, dict[str, str]] = {}
    for (state, county) in targets:
        want.setdefault(state, set()).add(county.lower())
        by_lower.setdefault(state, {})[county.lower()] = county
    out: dict[tuple[str, str], list[tuple[str, Listing]]] = {k: [] for k in targets}
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        state = str(rec.get("state") or "").upper()
        if state not in want:
            continue
        c = str(rec.get("county") or "").replace(" County", "").strip()
        if c.lower() not in want[state]:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if not _has_rod(raw):
            continue
        if isinstance(raw.get("lien_priority"), dict):
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS if k in rec})
        li.raw = dict(raw)
        county = by_lower[state][c.lower()]
        li.county, li.state = county, state
        key = li.dedupe_key()
        if key in exclude_keys:
            continue
        out[(state, county)].append((key, li))
    return out


def _raise_nc_cap(vendor_module, n: int) -> None:
    """The NC-chain family enforces its per-run lookup cap via an in-memory, per-process dict
    (rod/nc_polite.py) read fresh from an env var on every call -- raise it before this
    county's loop so a real backfill is never silently capped mid-county. Only applies to the
    ADAPTER branch of _status_fn; the sc_chain branch takes an explicit budget= instead."""
    adapter = getattr(vendor_module, "ADAPTER", None)
    if adapter is None:
        return
    cap_env = getattr(adapter, "cap_env", None) or "NC_ROD_MAX_LOOKUPS_PER_COUNTY"
    os.environ[cap_env] = str(n)


#: A plain error status is this family's catch-all for "the live call raised" (nc_platform.py's
#: _search_locked logs the real exception to nc_rod.search_failed and discards the detail by
#: the time search_by_name_status_sync returns -- see backfill_rod_generic_boardwide.py's own
#: comment on the same loss). 3 of these IN A ROW, with nothing else in between, means the
#: host itself is down, not a one-off bad row -- NC Stanly burned ~20 minutes retrying a dead
#: IP one row at a time, 77s a timeout, before this existed. Any non-error outcome (a real
#: result, walled, capped, noname) resets the streak: it is not this host being unreachable.
CONSECUTIVE_ERROR_LIMIT = 3


def process_county(state: str, county: str, vendor_module, cands: list[tuple[str, Listing]],
                   checked_at: str) -> tuple[dict[str, dict], dict, list[str], bool]:
    """Run every candidate row through this vendor's search_by_name_status; returns
    (patches, c_totals, truncated_keys, host_unreachable). Never touches the board -- the
    caller holds the lock around the write. truncated_keys is the caller's cue to mark those
    rows in rod_sweep_state.py so they stop inflating this county's eligible count.
    host_unreachable means CONSECUTIVE_ERROR_LIMIT errors landed back to back and this county's
    remaining candidates were NOT attempted this pass -- the caller benches it immediately."""
    _raise_nc_cap(vendor_module, len(cands) + 10)
    fn = _status_fn(vendor_module, LookupBudget(cap=len(cands) + 10))
    c_totals = {"stamped": 0, "truncated": 0, "walled": 0, "capped": 0, "error": 0,
               "noname": 0, "no_owner": 0}
    patches: dict[str, dict] = {}
    truncated_keys: list[str] = []
    consecutive_errors = 0
    host_unreachable = False
    for key, li in cands:
        name = _owner_name(li)
        if not name:
            c_totals["no_owner"] += 1
            consecutive_errors = 0
            continue
        try:
            docs, status, truncated = fn(state, county, name, max_docs=MAX_DOCS)
        except Exception as exc:  # noqa: BLE001 - one row never stops the sweep
            c_totals["error"] += 1
            consecutive_errors += 1
            if c_totals["error"] <= 3:
                print(f"  {county} {name!r}: EXC {type(exc).__name__}: {str(exc)[:120]}")
            if consecutive_errors >= CONSECUTIVE_ERROR_LIMIT:
                host_unreachable = True
                break
            continue
        if status == "noname":
            c_totals["noname"] += 1
            consecutive_errors = 0
            continue
        if status == "walled":
            c_totals["walled"] += 1
            consecutive_errors = 0
            continue
        if status == "capped":
            c_totals["capped"] += 1
            consecutive_errors = 0
            continue
        if status != "ok":
            c_totals["error"] += 1
            consecutive_errors += 1
            if consecutive_errors >= CONSECUTIVE_ERROR_LIMIT:
                host_unreachable = True
                break
            continue
        consecutive_errors = 0
        if truncated:
            c_totals["truncated"] += 1
            truncated_keys.append(key)
            continue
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
        patches[key] = {"raw": li.raw}
        c_totals["stamped"] += 1
    return patches, c_totals, truncated_keys, host_unreachable


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--list", action="store_true", help="print eligible-row table, no network")
    ap.add_argument("--county", default=None, help="force one 'STATE:County' instead of auto-pick")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    targets = build_targets()
    exclude_keys = sweep_state.truncated_keys(STATE_PATH)
    cooled = sweep_state.cooled_down_counties(STATE_PATH)

    print(f"scanning board once for {len(targets)} candidate counties...", flush=True)
    t0 = time.time()
    rows_by_target = candidates(docs_dir, targets, exclude_keys=exclude_keys)
    counts = {k: len(v) for k, v in rows_by_target.items() if v}
    print(f"board scan done in {round(time.time() - t0, 1)}s: "
          f"{len(counts)} counties with eligible rows, {sum(counts.values())} rows total "
          f"({len(exclude_keys)} truncated rows excluded, {len(cooled)} counties cooling down)")

    if args.list:
        for (state, county), n in sorted(counts.items(), key=lambda kv: -kv[1]):
            tag = f" [cooling down: {cooled[(state, county)]}]" if (state, county) in cooled else ""
            print(f"  {state} {county}: {n}{tag}")
        return 0

    if not counts:
        print("nothing left to do.")
        return 3

    if args.county:
        st, _, co = args.county.partition(":")
        target = (st.upper(), co)
        if target not in counts:
            print(f"REFUSING: {args.county} has no eligible rows (or is not a sweep target).")
            return 1
        # explicit --county overrides the cooldown; the auto-pick below does not.
    else:
        pickable = {k: n for k, n in counts.items() if k not in cooled}
        if not pickable:
            print(f"REFUSING: every county with eligible rows ({len(counts)}) is cooling down "
                  f"after a zero-progress pass. Re-run later, or force one with --county.")
            return 1
        target = max(pickable, key=lambda k: (pickable[k], k))

    state, county = target
    cands = rows_by_target[target]
    vendor_module = targets[target]
    print(f"\nprocessing {state} {county}: {len(cands)} eligible rows via {vendor_module.__name__}")

    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    checked_at = datetime.now(timezone.utc).isoformat()
    t1 = time.time()
    module_key = vendor_module.__name__.rsplit(".", 1)[-1]
    with rod_host_lock(REPO, module_key, owner="rod_lien_priority_sweep"):
        patches, c_totals, truncated, host_unreachable = process_county(
            state, county, vendor_module, cands, checked_at)
    print(f"{state} {county}: rows_eligible={len(cands)} {c_totals} elapsed={round(time.time() - t1, 1)}s"
          + (" HOST UNREACHABLE -- stopped early" if host_unreachable else ""))
    print(f"patches staged: {len(patches)}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0

    if truncated:
        sweep_state.record_truncated(STATE_PATH, truncated)
        print(f"{len(truncated)} rows marked truncated -- excluded from future passes "
              f"until the truncated-retry pass handles them.")

    if host_unreachable:
        sweep_state.record_host_unreachable(STATE_PATH, state, county)
        print(f"{state} {county}: {CONSECUTIVE_ERROR_LIMIT}+ consecutive connection errors -- "
              f"cooling down for {sweep_state.COOLDOWN_H}h, label 'host unreachable'.")
    elif c_totals["stamped"] == 0:
        sweep_state.record_zero_progress(STATE_PATH, state, county)
        print(f"{state} {county}: zero rows stamped this pass -- cooling down for "
              f"{sweep_state.COOLDOWN_H}h.")

    if not patches:
        print("nothing to write for this county.")
        return 0

    with board_lock(REPO, owner="rod_lien_priority_sweep", wait=1800, poll=10):
        wstats = patch_existing_rows(patches, {"rod_lien_priority_sweep": len(patches)},
                                     docs_dir=docs_dir)
        print("patch_existing_rows:", wstats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
