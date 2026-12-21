#!/usr/bin/env python3
"""Chunked, checkpointed runner for enrich_sc_divorce() over the whole board.

Found 2026-09-16: enrich_sc_divorce() is default-ON, free, live-verified,
fully compliant (public FCCMS PublicAccess party-name search, no CAPTCHA/
login defeated) — but it self-caps at FORECLOSURE_SC_DIVORCE_MAX (default
400) leads per run, sized for incremental nightly operation. A one-time dry
check (max_lookups=0, zero network calls) showed 31,036 of the ~34,714
eligible SC core-county leads (Spartanburg/Anderson/Pickens/Oconee/Cherokee/
Union/Laurens) have NEVER been checked. At the default cap that's ~78
nightly runs to reach parity; this script sweeps it in one campaign instead,
the same shape as backfill_flood_zone.py.

enrich_sc_divorce() already handles its own target selection (SC + core
county + has owner_name + stale), HOT/stale-first ordering, and a 1800s
internal wall-clock budget per call — so each call below naturally processes
however many leads fit in ~30 minutes regardless of the cap passed, and is
idempotent (skips anything already fetched within the refresh window). This
script just loops calls and checkpoints the board between them so an
interrupted run loses no progress.

REWRITTEN 2026-12-14 to stream the board instead of load_board(). The
original loaded the WHOLE board (913,536+ rows) once, held board_lock() for
the ENTIRE run (dry-run probe + every search round + every checkpoint
write), and wrote the FULL board via write_artifact() after every round (up
to MAX_ROUNDS_DEFAULT=60 times per invocation). Confirmed live (2026-12-10,
see project memory "low_yield_families_workflow"'s SC-divorce update): this
hits load_board()'s own 1200MB BOARD_LOAD_MAX_SOURCE_MB ceiling outright on
an 8GB Mac; with BOARD_LOAD_ALLOW_LARGE=1 on VM2 (22GB RAM) it climbed to
~22GB RSS before being killed — a near-repeat of the SAME failure
backfill_builder_distress.py hit on the same machine the day before.

THE FIX is NOT the simple "filter to a bounded subset" shape
backfill_comps.py's 2026-11-11 rewrite used, because unlike comps' candidate
set (rows missing raw.comps, trivially bounded by --counties/--max-rows),
enrich_sc_divorce() needs to RANK its entire eligible population (HOT/
stale-first ordering, plus an observed-hit-rate prior computed across every
previously-searched lead) before it can even decide which `cap` leads this
round should touch — and the eligible population here is NOT a small slice:
measured live (2026-12-14), 509,502 of this board's 913,536 rows are SC with
an owner_name and a resolvable FCCMS county code, averaging ~4.4KB of raw
JSON each (~2.2GB of JSON text alone before any Python-object inflation).
Materializing all of them as real Listings just to sort them would be
nearly as large a load as the original full-board problem this rewrite
exists to fix.

So this is a TWO-PASS design per round, read-only / no lock until the final
write:

  PASS 1 (_scan_thin): stream iter_board_rows() once, keep a tiny, FIXED-SIZE
  NamedTuple (_ThinRow) for every row that is state=='SC', has owner_name,
  and has a resolvable county code -- enrich_sc_divorce()'s own targets
  filter, minus staleness. A _ThinRow carries ONLY the handful of scalar
  fields _stale()/_imminent()/_divorce_age_days()/_yield_prior()/
  _source_hit_rates() actually read (raw['divorce']['fetched_at'/'case_count'],
  raw['distress_stack']['tier'], sale_date, source, owner_name, plus the
  identity fields dedupe_key() needs) -- never that row's full raw dict. This
  costs a small constant per row regardless of how big that row's real raw
  payload is, so retaining all 509K of them is bounded in a way retaining
  509K real Listings would not be.

  _select_targets mirrors enrich_sc_divorce()'s own
  `targets = [... and _stale(li, now)]; targets.sort(key=_order); targets[:cap]`
  line for line against this thin population, by calling the SAME private
  constants/helpers the real function uses (_county_code, is_entity,
  _REFRESH_DAYS, _REFRESH_HOT_DAYS, _MIN_SOURCE_SAMPLE, _UNSEEN_SOURCE_PRIOR,
  _BUSINESS_NAME_FACTOR -- all imported, never re-typed) with thin-row
  equivalents of _stale/_imminent/_divorce_age_days/_yield_prior/_order/
  _source_hit_rates (each a direct, mechanical port: attribute access on a
  Listing -> field access on a _ThinRow). Nothing about WHICH rows get
  selected or in what order changes.

  PASS 2: re-stream the board ONE more time, building REAL Listing objects
  (full, unmodified raw dict) for ONLY the <=`cap` rows pass 1 selected
  (matched by dedupe_key()) -- bounded by PER_CALL_CAP, never by board size.
  enrich_sc_divorce() ITSELF then runs UNCHANGED on exactly this bounded set
  (same handshake/search/_apply() code, same distress_stack.categories
  mutation -- nothing about the actual divorce search changed, only how the
  candidates reached it). The search phase runs with NO LOCK held, same as
  backfill_comps.py.

  The real raw dict matters here specifically because _apply() APPENDS to
  the EXISTING raw['distress_stack']['categories'] list in place rather than
  replacing raw['distress_stack'] wholesale -- and patch_existing_rows()
  merges a raw update only ONE level deep (plain dict.update()), so a patch
  built from anything less than the row's real, current distress_stack would
  silently destroy its other fields (tier/score/stack/signals/...) the
  moment a divorce category gets added. Pass 2 reads the real dict precisely
  so this diff-then-patch is safe (same gotcha test_backfill_heir_names.py's
  "RAW-UPDATE GOTCHA regression pin" guards for a different raw key).

Each round writes via patch_existing_rows() (only the rows actually searched
this round, diffed before/after), never write_artifact(). board_lock() wraps
ONLY that write. Each round re-runs pass 1/2 against the board as it stands
on disk at that moment, so a prior round's own patch is already reflected
(no round ever re-selects a row the previous round just refreshed).

Preserves the exact target-selection, ordering, hit-rate, search and
_apply() mutation logic (same functions, byte-identical behavior per row) --
only the I/O shape changed. enrichment_sc_divorce.py itself is untouched.

    python scripts/backfill_sc_divorce.py --dry-run
    python scripts/backfill_sc_divorce.py
    python scripts/backfill_sc_divorce.py --max-rounds 3   # testing
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple, Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_sc_divorce import (  # noqa: E402
    _BUSINESS_NAME_FACTOR, _MIN_SOURCE_SAMPLE, _REFRESH_DAYS, _REFRESH_HOT_DAYS,
    _UNSEEN_SOURCE_PRIOR, _county_code, enrich_sc_divorce,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import is_entity  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_existing_rows  # noqa: E402

PER_CALL_CAP = 3000  # upper bound; the enricher's own 1800s budget governs actual throughput
# A round must search at least this many leads to count as low-yield. Was 300,
# sized for full-speed rounds of ~1,000+. With the portal at ~9s per search a
# 30-minute round tops out around 200, so at 300 the rule could never fire and
# a run whose good leads were exhausted would keep searching until the
# supervisor's deadline. 100 searches at <1% is at most one hit; two such
# rounds in a row is the stop signal.
LOW_YIELD_MIN_SEARCHED = 100
LOW_YIELD_RATE = 0.01         # ...and find under 1% hits to count as low-yield
LOW_YIELD_ROUNDS = 2          # consecutive low-yield rounds before stopping
MAX_ROUNDS_DEFAULT = 60  # safety backstop; ~34.7K targets / ~500-900 per round

# Identity fields dedupe_key() needs, same set backfill_comps.py/patch_existing_rows() use.
_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")
# raw sub-keys enrich_sc_divorce()/_apply() can set on a SEARCHED row -- diffed before/after.
# distress_stack is watched (not just divorce) because _apply() appends to its EXISTING
# ['categories'] list in place; see module docstring's "RAW-UPDATE GOTCHA" paragraph.
_RAW_WATCH_KEYS = ("divorce", "distress_stack")


class _ThinRow(NamedTuple):
    """Just enough of one board row to replicate enrich_sc_divorce()'s own target-selection,
    staleness and ordering logic (see the module docstring) without paying for that row's full
    raw dict. Every field here is read by one of the _thin_* helpers below; nothing else."""
    source: str
    owner_name: str
    fetched_at: Optional[str]
    case_count: int
    tier: Optional[str]
    sale_date: Optional[str]
    state: str
    county: str
    parcel_id: Optional[str]
    street_address: Optional[str]
    zip_code: Optional[str]
    case_number: Optional[str]
    source_url: Optional[str]


def _thin_row(rec: dict) -> _ThinRow:
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    dv = raw.get("divorce") if isinstance(raw.get("divorce"), dict) else {}
    ds = raw.get("distress_stack") if isinstance(raw.get("distress_stack"), dict) else {}
    return _ThinRow(
        source=rec.get("source") or "",
        owner_name=rec.get("owner_name") or "",
        fetched_at=dv.get("fetched_at"),
        case_count=dv.get("case_count") or 0,
        tier=ds.get("tier"),
        sale_date=rec.get("sale_date"),
        state=rec.get("state") or "",
        county=rec.get("county") or "",
        parcel_id=rec.get("parcel_id"),
        street_address=rec.get("street_address"),
        zip_code=rec.get("zip_code"),
        case_number=rec.get("case_number"),
        source_url=rec.get("source_url"),
    )


# ---- thin-row mirrors of enrichment_sc_divorce.py's private helpers. Each is a direct,
# mechanical port (Listing attribute access -> _ThinRow field access) of the function it is
# named after; the constants and is_entity() above are IMPORTED from the real module, never
# re-typed, so only the row SHAPE can drift here, never the rule.

def _thin_age_days(row: _ThinRow, now: datetime) -> Optional[float]:
    if not row.fetched_at:
        return None
    try:
        dt = datetime.fromisoformat(row.fetched_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now - dt).total_seconds() / 86400.0
    except Exception:  # noqa: BLE001
        return None


def _thin_imminent(row: _ThinRow, now: datetime) -> bool:
    if row.tier == "HOT":
        return True
    if row.sale_date:
        try:
            d = datetime.fromisoformat(str(row.sale_date)[:10]).replace(tzinfo=timezone.utc)
            return 0 <= (d - now).days <= 30
        except Exception:  # noqa: BLE001
            return False
    return False


def _thin_stale(row: _ThinRow, now: datetime) -> bool:
    age = _thin_age_days(row, now)
    window = _REFRESH_HOT_DAYS if _thin_imminent(row, now) else _REFRESH_DAYS
    return age is None or age >= window


def _thin_source_hit_rates(rows: list[_ThinRow]) -> dict[str, float]:
    seen: dict[str, int] = {}
    hits: dict[str, int] = {}
    for row in rows:
        if not row.fetched_at:
            continue
        seen[row.source] = seen.get(row.source, 0) + 1
        hits[row.source] = hits.get(row.source, 0) + (1 if row.case_count else 0)
    return {s: hits[s] / n for s, n in seen.items() if n >= _MIN_SOURCE_SAMPLE}


def _thin_yield_prior(row: _ThinRow, rates: dict[str, float]) -> float:
    prior = rates.get(row.source, _UNSEEN_SOURCE_PRIOR)
    if is_entity(row.owner_name):
        prior *= _BUSINESS_NAME_FACTOR
    return prior


def _thin_order_key(row: _ThinRow, now: datetime, rates: dict[str, float]):
    age = _thin_age_days(row, now)
    if age is not None:
        return (True, -age)
    return (False, -_thin_yield_prior(row, rates))


def _dedupe_key(li: Listing) -> Optional[str]:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _dedupe_key_of_thin(row: _ThinRow) -> Optional[str]:
    li = Listing.model_construct(state=row.state, county=row.county, parcel_id=row.parcel_id,
                                  street_address=row.street_address, zip_code=row.zip_code,
                                  case_number=row.case_number, source_url=row.source_url)
    return _dedupe_key(li)


def _select_targets(thin_rows: list[_ThinRow], cap: int,
                    now: Optional[datetime] = None) -> tuple[list[_ThinRow], int]:
    """Mirrors enrich_sc_divorce()'s own
    `targets = [... and _stale(li, now)]; targets.sort(key=_order); targets[:cap]`
    against the thin population. Returns (selected, total_pending)."""
    now = now or datetime.now(timezone.utc)
    rates = _thin_source_hit_rates(thin_rows)
    pending = [r for r in thin_rows if _thin_stale(r, now)]
    pending.sort(key=lambda r: _thin_order_key(r, now, rates))
    return pending[:cap], len(pending)


def scan_thin(docs: Path) -> tuple[list[_ThinRow], int]:
    """PASS 1 for one round: stream the board, keep a thin record for every
    state==SC + owner_name + resolvable-county row (enrich_sc_divorce()'s own
    pre-staleness filter) -- read-only, no lock. Re-run each round so a prior
    round's own patch is already reflected on the next scan.

    Also requires parcel_id or street_address or (case_number and county) --
    i.e. excludes any row whose dedupe_key() would fall through to the generic
    'url:{source_url}' branch. Found live 2026-12-17: bulk county tax-portal
    ingestions (qpaybill-style, one shared URL for every row) give thousands
    of rows no other identity signal -- 1,020 Orangeburg + smaller Lexington/
    Newberry/Laurens clusters all collapsed onto one dedupe_key each.
    build_patches()'s own in-batch collision guard correctly refuses to patch
    them (same protection backfill_voter_phone.py needed after its one real
    match got stamped onto 11,029 unrelated Madison County rows sharing a
    single bulk-portal URL), but a row dropped there is never marked fetched,
    so _thin_order_key()'s never-fetched-sorts-first rule puts it straight
    back at the head of every future round's queue -- a permanent, self-
    perpetuating stuck cluster rather than a one-time wasted search. This
    guard stops any row with no real identity signal from ever entering the
    candidate pool in the first place, same shape as backfill_voter_phone.py's
    own guard (scripts/backfill_voter_phone.py's _candidates())."""
    thin: list[_ThinRow] = []
    scanned = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        if rec.get("state") != "SC":
            continue
        if not rec.get("owner_name"):
            continue
        if _county_code(rec.get("county")) is None:
            continue
        if not (rec.get("parcel_id") or rec.get("street_address")
                or (rec.get("case_number") and rec.get("county"))):
            continue
        thin.append(_thin_row(rec))
    return thin, scanned


def fetch_full_rows(docs: Path, want_keys: set[str]) -> tuple[list[Listing], list[Optional[str]],
                                                               list[dict]]:
    """PASS 2: re-stream the board, building a REAL Listing (full, unmodified raw dict) for
    only the rows whose dedupe_key() is in `want_keys` -- the <=PER_CALL_CAP rows pass 1
    selected. Filtering to state=='SC' before computing dedupe_key() is a pure optimization:
    every key in `want_keys` was itself derived from an SC row in pass 1, and dedupe_key()'s
    own identity fields (state, or a zip/county/case_number that is state-bound in practice)
    make a cross-state collision implausible -- see module docstring."""
    candidates: list[Listing] = []
    keys: list[Optional[str]] = []
    before: list[dict] = []
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if rec.get("state") != "SC":
            continue
        li = Listing.model_construct(
            **{k: rec.get(k) for k in _IDENTITY_FIELDS},
            source=rec.get("source"), owner_name=rec.get("owner_name"),
            sale_date=rec.get("sale_date"),
            raw=rec.get("raw") if isinstance(rec.get("raw"), dict) else {},
        )
        key = _dedupe_key(li)
        if key is None or key not in want_keys:
            continue
        candidates.append(li)
        keys.append(key)
        raw = li.raw if isinstance(li.raw, dict) else {}
        before.append(copy.deepcopy({k: raw.get(k) for k in _RAW_WATCH_KEYS}))
    return candidates, keys, before


def build_patches(candidates: list[Listing], keys: list[Optional[str]],
                  before: list[dict]) -> tuple[dict[str, dict], int]:
    """Diff + patch -- same pattern as backfill_comps.py: only rows whose watched raw keys
    actually changed get a patch, keyed by dedupe_key(), skipping any key this batch could not
    uniquely resolve (a true collision, not merely "not found" -- callers only ever reach here
    with keys pass 1 itself derived, so collisions are expected to be rare)."""
    key_counts: dict[str, int] = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1

    patches: dict[str, dict] = {}
    collisions = 0
    for li, key, b4 in zip(candidates, keys, before):
        raw = li.raw if isinstance(li.raw, dict) else {}
        after = {k: raw.get(k) for k in _RAW_WATCH_KEYS}
        changed = {k: v for k, v in after.items() if v != b4.get(k)}
        if not changed:
            continue
        if key is None:
            continue
        if key_counts.get(key, 0) > 1:
            collisions += 1
            continue
        patches[key] = {"raw": changed}
    return patches, collisions


def stop_decision(stats: dict, low_rounds: int) -> tuple[bool, str, int]:
    """(stop?, reason, new consecutive-low-yield count) after one enrich round.

    A throttle abort stops the run: the enricher's 12-consecutive-failure guard
    means FCCMS is failing calls, and starting the next round immediately
    (re-handshake, another ~1,000 requests) just keeps pushing on a portal that
    is already pushing back. Found 2026-09-18: round 4 aborted with 51 errors
    and the script, which only checked for a failed handshake, went straight on.
    """
    if stats.get("error") == "handshake_failed":
        return True, "FCCMS handshake failed — stopping (resumable).", low_rounds
    if stats.get("aborted_throttled"):
        return True, ("FCCMS is failing calls (throttle guard tripped after "
                      f"{stats.get('errors', 0)} errors) — stopping so the portal can "
                      "recover; rerun later (resumable)."), low_rounds
    low = (stats.get("searched", 0) >= LOW_YIELD_MIN_SEARCHED and
           stats.get("with_divorce", 0) / max(1, stats["searched"]) < LOW_YIELD_RATE)
    low_rounds = low_rounds + 1 if low else 0
    if low_rounds >= LOW_YIELD_ROUNDS:
        return True, (f"{low_rounds} consecutive rounds under {LOW_YIELD_RATE:.0%} hit rate "
                      "— remaining leads are low-yield, stopping (resumable)."), low_rounds
    return False, "", low_rounds


# Found 2026-12-21: with board_lock(..., wait=3600, poll=10) silently retries for up to
# an hour with zero output and zero CPU whenever the lock is busy -- indistinguishable
# from a hung process (confirmed twice live: ps showed near-zero CPU time and lsof showed
# no open connections for the whole wait, which looked exactly like a real hang until the
# code was read). The 3600s budget itself was never unbounded -- BoardLockBusy does fire
# once it elapses -- the actual problem was the silence, plus a budget longer than any
# contention this fleet has needed losing a round over (observed worst case: ~2h once, but
# losing a round here is cheap and automatic -- the same leads are re-selected next run).
# This wraps the same board_lock() in short sub-waits so progress prints every
# _LOCK_PROGRESS_EVERY_S, and lowers the overall budget to _LOCK_TOTAL_WAIT_S.
_LOCK_TOTAL_WAIT_S = 900
_LOCK_PROGRESS_EVERY_S = 60


def patch_with_lock_progress(repo: Path, round_n: int, patches: dict, collisions: int) -> None:
    """Take the board lock and patch, printing progress instead of hanging silently.

    Raises nothing: on a BoardLockBusy that persists past _LOCK_TOTAL_WAIT_S it prints the
    same "patches lost, redone next run" message main() always has and returns -- losing
    the round is the designed, safe outcome, not a failure to propagate.
    """
    deadline = time.monotonic() + _LOCK_TOTAL_WAIT_S
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(f"board lock still busy after {_LOCK_TOTAL_WAIT_S}s -- round {round_n}'s "
                  f"{len(patches):,} patches lost; the same leads will be re-selected "
                  "(still stale) and redone next run.", flush=True)
            return
        this_wait = min(_LOCK_PROGRESS_EVERY_S, remaining)
        try:
            with board_lock(repo, owner="backfill_sc_divorce", wait=this_wait, poll=10):
                result = patch_existing_rows(
                    patches,
                    {"backfill_sc_divorce_checkpoint": f"round={round_n}, n={len(patches)}"},
                    docs_dir=repo / "docs")
            print(f"  [checkpoint] patched {result.get('applied', 0):,} rows after round "
                  f"{round_n} (collisions dropped: {collisions})", flush=True)
            return
        except BoardLockBusy as exc:
            if time.monotonic() >= deadline:
                print(f"{exc} -- round {round_n}'s {len(patches):,} patches lost; the same "
                      "leads will be re-selected (still stale) and redone next run.", flush=True)
                return
            print(f"[lock] still waiting on the board lock ({exc}); "
                  f"{deadline - time.monotonic():.0f}s left of this round's budget", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-rounds", type=int, default=MAX_ROUNDS_DEFAULT)
    args = ap.parse_args()

    docs = REPO / "docs"

    thin_rows, scanned = scan_thin(docs)
    print(f"board rows: {scanned:,} | SC+owner_name+county eligible: {len(thin_rows):,}")

    if args.dry_run:
        _, total_pending = _select_targets(thin_rows, cap=0)
        print(f"pending (never-checked or stale): {total_pending:,}")
        print("\nDRY RUN — nothing written.")
        return 0

    totals = {"searched": 0, "with_divorce": 0, "cases_found": 0, "errors": 0}
    round_n = 0
    low_rounds = 0
    while round_n < args.max_rounds:
        round_n += 1
        if round_n > 1:
            thin_rows, scanned = scan_thin(docs)  # re-read: prior round's patch already landed

        selected, total_pending = _select_targets(thin_rows, cap=PER_CALL_CAP)
        if not selected or total_pending == 0:
            print("no targets left this round — backfill complete.")
            break

        want_keys = {k for k in (_dedupe_key_of_thin(r) for r in selected) if k is not None}
        candidates, keys, before = fetch_full_rows(docs, want_keys)

        # enrich_sc_divorce() UNCHANGED -- max_lookups=len(candidates) so its own internal
        # re-filter/re-sort/re-cap (trivially a no-op re-selection of the same bounded set
        # pass 1 already chose) does not trim anything further.
        stats = asyncio.run(enrich_sc_divorce(candidates, max_lookups=len(candidates)))
        for k in totals:
            totals[k] += stats.get(k, 0)
        print(f"round {round_n}: {stats}  (running totals: {totals})", flush=True)

        patches, collisions = build_patches(candidates, keys, before)
        if patches:
            patch_with_lock_progress(REPO, round_n, patches, collisions)
        else:
            print(f"  [checkpoint] nothing to patch after round {round_n} "
                  f"(collisions dropped: {collisions})", flush=True)

        if stats.get("targets", 0) == 0 or stats.get("pending", 0) == 0:
            print("no targets left this round — backfill complete.")
            break
        stop, reason, low_rounds = stop_decision(stats, low_rounds)
        if stop:
            print(reason, flush=True)
            break

    print(f"\n=== RESULTS === {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
