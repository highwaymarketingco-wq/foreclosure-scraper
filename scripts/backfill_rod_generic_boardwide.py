#!/usr/bin/env python3
"""Board-wide raw['rod'] production for the NC ROD platform families that the owner's
2026-12-21 investigation found genuinely CAPTCHA/login-free on a real 30-row live sample:
nc_cott_v4, nc_lookup, nc_tyler. nc_ors held pending a bigger clean sample. nc_cchs_classic is
cleared too, as of 2026-12-22, but ONLY for Surry -- Hermes's probe
(docs/reports/2026-12-22_nc_cchs_classic_probe.md) found Orange and Stanly's "wall" was never
a real anti-bot wall, just this family's plain-requests session failing a TLS fingerprint
check (Orange) or a moved/Cloudflare-fronted host (Stanly); Surry was 10/10 over plain HTTP,
genuinely clean. Orange needs a curl_cffi-impersonating session and Stanly a browser-minted
token -- both Hermes's lane (queued), so RESTRICTED_COUNTIES below keeps this driver off them
even though ROD_CONFIG lists all three under nc_cchs_classic.

WALL LABELING. Because nc_cchs_classic's "wall" on Orange/Stanly is really a client-fingerprint
403, not a genuine CAPTCHA/anti-bot block, a wall event for this family is recorded with the
label "blocked for plain HTTP" (WALL_LABELS below) instead of the generic "walled" the other
three families use -- so scripts/rod_wall_state.py's bench/pause bookkeeping is unaffected, but
anyone reading --status sees the real cause instead of a word that implies the wrong fix.

WHY A NEW DRIVER, NOT JUST TURNING THE FLAG ON. enrichment_generic_rod.enrich_generic_rod()
is wired into main.py's full pipeline, which has been dormant since October (merge_prior_board
ceiling; see docs/HANDOFF.md). Flipping the flag alone changes nothing until main.py runs
board-wide again. This script calls enrich_generic_rod() directly against a bounded,
board-streamed batch -- the same "call the real enricher through a thin, scoped driver"
pattern every backfill script in this repo already uses, just for raw['rod'] production
instead of a later derived field. The platform flag and every cap below are raised only in
THIS process's own environment, never in ROD_CONFIG or any committed file -- stopping the
loop (the stop file) returns the repo to today's default-off state with nothing to revert.

TWO CAPS, TWO LIFETIMES. GENERIC_ROD_MAX_PER_COUNTY is read ONCE at import time by
enrichment_generic_rod.py (frozen as a module constant) -- raised here via os.environ
*before* that module is first imported, or it has no effect. NC_ROD_MAX_LOOKUPS_PER_COUNTY
(rod/nc_polite.py) is read fresh on every call, so it is raised right before each chunk
instead.

OWNER NAME. enrich_generic_rod() reads li.owner_name only (the GIS-backfilled tax-record
owner), never li.defendant (the court-filing party name) -- a materially smaller set than
"the row has some name on it." This driver sets li.owner_name = owner_name or defendant so
the real eligible population (defendant-only rows included) gets a real lookup instead of
being silently skipped for a field the row never had reason to carry.

HOST SAFETY: scripts/rod_host_lock.py, keyed by vendor module name, held only around the
chunk's real network call -- so scripts/backfill_rod_lien_priority_sweep.py's own loop (many
of the same ROD_CONFIG counties, same hosts) never collides with this one. Only coordinates
processes on the SAME machine; every cleared family runs on this Mac for now (VM1 was at 95%
disk with 22 other processes as of 2026-12-21, not a safe target; VM3 (docs/HANDOFF.md item
146) is real and healthy and is the planned destination for nc_lookup once its 500-lookup
hand-check passes -- see HANDOFF for the corrected VM count, three, not two).

GENTLER THAN THE LIVE SAMPLE, PER OWNER DIRECTION 2026-12-21 (two of five families pushed
back on a 30-row sample):
  * +2s on top of nc_polite.py's existing 1.6s per-host gap (in-process attribute override,
    not a file edit -- reverts the moment this process exits).
  * scripts/rod_wall_state.py benches a county for 24h on its first wall this run, logged;
    3 walled counties for one family in a rolling 24h window pauses that whole family (also
    24h) and this script refuses to run it again until the state clears.
  * no retries inside a walled county -- enrich_generic_rod() already does not stamp a walled
    or truncated row, so nothing extra is needed there; this driver's only addition is noticing
    the wall (parsed from this process's own structlog output, the same "nc_rod.walled" line
    the live sample used) and benching the county for next time.
  * a running real-lookup counter per family: a hand-check checkpoint at 500, a hard stop at
    5000 -- scripts/rod_wall_state.py tracks it, this script refuses to start a new chunk for
    a family once a checkpoint is hit until `--clear-checkpoint` is passed (meant to be run
    by whoever just did the hand-check / wrote the report, not by the unattended loop).

SCREENED STAMPS. enrich_generic_rod() already stamps every real, non-truncated, non-walled
lookup under raw['rod'] -- a hit gets the real classify_rod_docs() shape, a clean negative
gets screened_none_found=True. Truncated and walled rows get no stamp and are retried later.
Nothing extra needed here; this comment exists so the next reader doesn't go looking for it.

ONE (family, chunk) PER INVOCATION, same reasoning as the lien_priority sweep: a killed run
loses at most one in-flight chunk, nothing else needs to be remembered between invocations
except the wall/checkpoint state file, which is itself safe to read at any point.
See scripts/rod_generic_boardwide_loop.sh for the detached, resumable wrapper (one process
per family, each its own pidfile/log/stop file).

    python scripts/backfill_rod_generic_boardwide.py --list
    python scripts/backfill_rod_generic_boardwide.py --status --family nc_tyler
    python scripts/backfill_rod_generic_boardwide.py --dry-run --family nc_tyler
    python scripts/backfill_rod_generic_boardwide.py --family nc_tyler   # one real chunk
    python scripts/backfill_rod_generic_boardwide.py --family nc_tyler --clear-checkpoint
"""
from __future__ import annotations

import argparse
import asyncio
import io
import os
import re
import sys
import time
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

CHUNK_SIZE = 60
EXTRA_GAP_S = 2.0
STATE_PATH = REPO / "var" / "rod_generic_boardwide_state.json"

# Frozen at import time by enrichment_generic_rod.py -- must be set before that import.
os.environ.setdefault("GENERIC_ROD_MAX_PER_COUNTY", str(CHUNK_SIZE))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_generic_rod import ROD_CONFIG, enrich_generic_rod  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.rod import nc_polite  # noqa: E402
from foreclosure_scraper.rod_binding import name_search_done, name_search_patch  # noqa: E402
from rod_host_lock import rod_host_lock  # noqa: E402
import rod_wall_state as wall_state  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

#: Cleared 2026-12-21 (clean 30-row live sample, zero walls/errors); nc_cchs_classic added
#: 2026-12-22, Surry only (see RESTRICTED_COUNTIES and the module docstring). nc_ors is
#: deliberately left out, pending a bigger clean sample.
CLEARED_FAMILIES = {
    "nc_cott_v4": "FORECLOSURE_NC_COTT_ROD",
    "nc_lookup": "FORECLOSURE_NC_LOOKUP_ROD",
    "nc_tyler": "FORECLOSURE_NC_TYLER_ROD",
    "nc_cchs_classic": "FORECLOSURE_NC_CCHS_CLASSIC_ROD",
}

#: Families cleared for only a subset of their ROD_CONFIG counties. Orange and Stanly stay
#: off this driver (Hermes's lane) even though ROD_CONFIG lists them under nc_cchs_classic too.
RESTRICTED_COUNTIES: dict[str, set[str]] = {
    "nc_cchs_classic": {"Surry"},
}

#: A wall event's label in rod_wall_state, per family; "walled" (the implied default) for
#: everything except nc_cchs_classic, whose wall is a client-fingerprint 403, not a real one.
WALL_LABELS: dict[str, str] = {
    "nc_cchs_classic": "blocked for plain HTTP",
}

_WALLED_RE = re.compile(r"nc_rod\.walled\b.*?\bcounty=(\S+)")

#: nc_rod.search_failed fires on a caught exception during the live call (nc_platform.py's
#: _search_locked) -- the same log line scripts/backfill_rod_lien_priority_sweep.py uses for
#: its own per-row consecutive-error counter. This driver has no per-row hook into
#: enrich_generic_rod()'s own async loop (it runs several counties concurrently inside one
#: call), so it cannot stop a county's pass mid-flight the way the sweep does; instead it
#: counts this county's search_failed lines across the whole chunk after the fact and benches
#: any county at or past the threshold for the NEXT chunk. Not strictly "3 IN A ROW" (lines
#: from concurrent counties interleave in whatever order asyncio scheduled them), but each
#: chunk is capped at CHUNK_SIZE targets total, so 3+ failures for one specific county within
#: one chunk is already a strong, rare signal -- added 2026-12-22 after NC Stanly burned ~20
#: minutes of the sweep's own loop on a dead host before that script's version of this fix.
_SEARCH_FAILED_RE = re.compile(r"nc_rod\.search_failed\b.*?\bcounty=(\S+)")
HOST_UNREACHABLE_THRESHOLD = 3

#: 2026-12-22: a VM3 dry-run of nc_lookup hung indefinitely -- asyncio event loop parked in
#: epoll_wait, zero CPU progress, no exception ever raised (so nc_rod.search_failed never
#: fired; the 3-consecutive-errors rule above cannot see a hang that throws nothing). A plain
#: curl to the same host from the same machine answered in under a second, so this is not
#: host unreachability -- something in the live call's own session/request flow can block
#: forever with no timeout of its own. CHUNK_TIMEOUT_S bounds the whole chunk call so a repeat
#: ends that chunk instead of hanging the process (and so the shell loop) forever. Generous:
#: real chunks observed on the Mac run 150-460s; a county actually needing all of this is
#: already in serious trouble and worth stopping regardless.
_COUNTY_START_RE = re.compile(r"generic_rod\.county_start\b.*?\bcounty=(\S+)")
CHUNK_TIMEOUT_S = 900


async def _enrich_with_timeout(listings):
    """asyncio.wait_for cancels the enrich_generic_rod() task past CHUNK_TIMEOUT_S instead of
    blocking forever; whatever rows it finished before that stay stamped on their Listing
    objects (each row's li.raw is set in one atomic assignment, never partially), so the
    caller still writes real completed work -- only the stragglers are lost, not the chunk."""
    try:
        return await asyncio.wait_for(enrich_generic_rod(listings), timeout=CHUNK_TIMEOUT_S)
    except asyncio.TimeoutError:
        return {"timed_out": True}


def family_counties(family: str) -> list[str]:
    counties = [c for (s, c), v in ROD_CONFIG.items() if s == "NC" and v[0] == family]
    restrict = RESTRICTED_COUNTIES.get(family)
    if restrict is not None:
        counties = [c for c in counties if c in restrict]
    return counties


def eligible_rows(docs_dir: Path, family: str, limit: int,
                   benched: set[str]) -> list[tuple[str, Listing]]:
    """Up to `limit` board rows for this family with no raw['rod'] at all yet (and not in a
    currently-benched county), each turned into a real Listing with owner_name set from
    owner_name or (falling back to) defendant."""
    counties = {c.lower() for c in family_counties(family)} - {c.lower() for c in benched}
    out: list[tuple[str, Listing]] = []
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("state") or "").upper() != "NC":
            continue
        c = str(rec.get("county") or "").replace(" County", "").strip()
        if c.lower() not in counties:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if name_search_done(raw):
            continue
        owner = rec.get("owner_name") or rec.get("defendant")
        if not owner:
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS if k in rec})
        li.raw = dict(raw)
        li.county, li.state = c, "NC"
        li.owner_name = owner
        out.append((li.dedupe_key(), li))
        if len(out) >= limit:
            break
    return out


def count_eligible(docs_dir: Path, family: str, benched: set[str] | None = None) -> int:
    benched = benched or set()
    counties = {c.lower() for c in family_counties(family)} - {c.lower() for c in benched}
    n = 0
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("state") or "").upper() != "NC":
            continue
        c = str(rec.get("county") or "").replace(" County", "").strip()
        if c.lower() not in counties:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if name_search_done(raw):
            continue
        if rec.get("owner_name") or rec.get("defendant"):
            n += 1
    return n


def _raise_caps(family: str, n: int) -> None:
    os.environ["NC_ROD_MAX_LOOKUPS_PER_COUNTY"] = str(n)
    # platform-specific cap_env overrides (nc_lrsearch/sc_countyfusion today; none of the
    # cleared families override it, but set it defensively if that ever changes).
    from foreclosure_scraper.enrichment_generic_rod import _get_module
    mod = _get_module(family)
    adapter = getattr(mod, "ADAPTER", None)
    cap_env = getattr(adapter, "cap_env", None) if adapter is not None else None
    if cap_env:
        os.environ[cap_env] = str(n)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--status", action="store_true", help="print wall/checkpoint state, no network")
    ap.add_argument("--family", default=None, choices=sorted(CLEARED_FAMILIES))
    ap.add_argument("--clear-checkpoint", action="store_true",
                     help="after a hand-check / report, let the named family run past 500 or 5000")
    args = ap.parse_args()

    docs_dir = REPO / "docs"

    if args.clear_checkpoint:
        if not args.family:
            print("REFUSING: --clear-checkpoint needs --family.")
            return 1
        state = wall_state._load(STATE_PATH)
        cleared = state["checkpoint"].pop(args.family, None)
        if cleared:
            ever = state["checkpoint_cleared_ever"].setdefault(args.family, [])
            if cleared not in ever:
                ever.append(cleared)
        wall_state._save(STATE_PATH, state)
        print(f"{args.family}: checkpoint cleared.")
        return 0

    if args.status:
        families = [args.family] if args.family else sorted(CLEARED_FAMILIES)
        for family in families:
            st = wall_state.status(STATE_PATH, family)
            benched = sorted(st["benched_counties"])
            labels = st["benched_labels"]
            benched_str = [f"{c} ({labels[c]})" if labels.get(c, "walled") != "walled" else c
                           for c in benched]
            print(f"  {family}: benched={benched_str} "
                  f"family_paused_until={st['family_paused_until']} "
                  f"lookups_done={st['lookups_done']} checkpoint={st['checkpoint']}")
        return 0

    if args.list:
        for family in sorted(CLEARED_FAMILIES,
                              key=lambda f: -count_eligible(docs_dir, f)):
            st = wall_state.status(STATE_PATH, family)
            n = count_eligible(docs_dir, family, st["benched_counties"])
            print(f"  {family}: {n} eligible (benched: {sorted(st['benched_counties'])})")
        return 0

    if args.family:
        family = args.family
        st = wall_state.status(STATE_PATH, family)
        if st["family_paused_until"]:
            print(f"REFUSING: {family} is paused until {st['family_paused_until']} "
                  f"(3+ walled counties in 24h).")
            return 1
        if st["checkpoint"]:
            print(f"REFUSING: {family} hit checkpoint '{st['checkpoint']}' "
                  f"({st['lookups_done']} lookups done) -- hand-check / report, then "
                  f"re-run with --clear-checkpoint.")
            return 1
        n = count_eligible(docs_dir, family, st["benched_counties"])
        if n == 0:
            print(f"REFUSING: {family} has no eligible rows outside benched counties.")
            return 1
    else:
        best, best_n, best_st = None, 0, None
        for f in CLEARED_FAMILIES:
            st = wall_state.status(STATE_PATH, f)
            if st["family_paused_until"] or st["checkpoint"]:
                continue
            n = count_eligible(docs_dir, f, st["benched_counties"])
            if n > best_n or (n == best_n and best is not None and f < best):
                best, best_n, best_st = f, n, st
        if best is None:
            print("nothing left to do (every cleared family is paused, checkpointed, or empty).")
            return 3
        family, st = best, best_st

    print(f"processing family {family}", flush=True)
    rows = eligible_rows(docs_dir, family, CHUNK_SIZE, st["benched_counties"])
    if not rows:
        print(f"{family}: nothing eligible this pass.")
        return 0
    keys = [k for k, _ in rows]
    listings = [li for _, li in rows]

    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    env_flag = CLEARED_FAMILIES[family]
    os.environ[env_flag] = "1"
    _raise_caps(family, len(listings) + 10)
    nc_polite.MIN_GAP_S = nc_polite.MIN_GAP_S + EXTRA_GAP_S

    buf = io.StringIO()
    t0 = time.time()
    with rod_host_lock(REPO, family, owner="rod_generic_boardwide"):
        with redirect_stdout(_Tee(sys.stdout, buf)), redirect_stderr(_Tee(sys.stderr, buf)):
            stats = asyncio.run(_enrich_with_timeout(listings))
    elapsed = round(time.time() - t0, 1)
    print(f"{family}: chunk={len(listings)} stats={stats} elapsed={elapsed}s")

    if stats.get("timed_out"):
        timed_out_counties = sorted(set(_COUNTY_START_RE.findall(buf.getvalue())))
        print(f"{family}: CHUNK TIMEOUT past {CHUNK_TIMEOUT_S}s -- "
              f"counties in this chunk: {timed_out_counties}")
        if timed_out_counties:
            wr0 = wall_state.record_walls(STATE_PATH, family, timed_out_counties,
                                          label="host unreachable")
            print(f"{family}: benched as host unreachable: {timed_out_counties} "
                  f"(24h strikes={wr0['strikes_24h']}, family_paused={wr0['family_paused']})")
            if wr0["family_paused"]:
                print(f"FAMILY PAUSED: {family} hit {wr0['strikes_24h']} walled/unreachable "
                      f"counties in 24h.")

    walled_counties = sorted(set(_WALLED_RE.findall(buf.getvalue())))
    if walled_counties:
        label = WALL_LABELS.get(family, "walled")
        wr = wall_state.record_walls(STATE_PATH, family, walled_counties, label=label)
        print(f"{family}: {label} this pass: {walled_counties} "
              f"(24h strikes={wr['strikes_24h']}, family_paused={wr['family_paused']})")
        if wr["family_paused"]:
            print(f"FAMILY PAUSED: {family} hit {wr['strikes_24h']} walled counties in 24h.")

    failed_counts = Counter(_SEARCH_FAILED_RE.findall(buf.getvalue()))
    unreachable_counties = sorted(c for c, n in failed_counts.items() if n >= HOST_UNREACHABLE_THRESHOLD)
    if unreachable_counties:
        wr2 = wall_state.record_walls(STATE_PATH, family, unreachable_counties, label="host unreachable")
        print(f"{family}: host unreachable this pass: {unreachable_counties} "
              f"(24h strikes={wr2['strikes_24h']}, family_paused={wr2['family_paused']})")
        if wr2["family_paused"]:
            print(f"FAMILY PAUSED: {family} hit {wr2['strikes_24h']} walled/unreachable counties in 24h.")

    searched = int(stats.get("searched") or 0)
    if searched:
        cp = wall_state.add_lookups(STATE_PATH, family, searched)
        if cp["crossed"]:
            print(f"CHECKPOINT: {family} crossed '{cp['crossed']}' at {cp['total']} lookups. "
                  f"Hand-check 10 hits for name correctness, report, then re-run with "
                  f"--clear-checkpoint to continue.")

    patches = {}
    for key, li in zip(keys, listings):
        p = name_search_patch(li.raw)         # candidates; raw['rod'] only when bound or cleared
        if p:
            patches[key] = {"raw": p}
    print(f"patches staged: {len(patches)}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0

    if not patches:
        print("nothing to write this pass.")
        return 0

    with board_lock(REPO, owner="rod_generic_boardwide", wait=1800, poll=10):
        wstats = patch_existing_rows(patches, {"rod_generic_boardwide": len(patches)},
                                     docs_dir=docs_dir)
        print("patch_existing_rows:", wstats)
    return 0


class _Tee(io.TextIOBase):
    """Writes to both the real stream (so the outer log file still sees everything) and a
    buffer this process inspects afterward for 'nc_rod.walled' lines."""

    def __init__(self, real, buf: io.StringIO) -> None:
        self._real = real
        self._buf = buf

    def write(self, s: str) -> int:
        self._buf.write(s)
        return self._real.write(s)

    def flush(self) -> None:
        self._real.flush()


if __name__ == "__main__":
    raise SystemExit(main())
