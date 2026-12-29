#!/usr/bin/env python3
"""Standalone county-jail roster backfill (build queue J-02).

The bulk rosters are coded in enrichment_jail_bookings.ROSTERS, but the only
board-side caller is the full pipeline (main.py), which has not finished a run
since late July. Cleveland, Transylvania and Lincoln therefore carry zero
incarceration leads even though their rosters answer (Cleveland and Lincoln
CentralSquare P2C jqGrid, Transylvania Southern Software Citizen Connect).

This fetches each roster ONCE, indexes it by (last, first) and flags board leads
whose person-owner name matches exactly, through the SAME match rule the
pipeline uses (enrichment_jail_bookings.match_rosters). The signal is low
confidence: raw['jail_booking'] plus raw['incarceration'] (distress_score weight
8), meaningful only stacked with other distress. Scores are not recomputed here;
run scripts/patch_distress_score.py afterwards (or wait for the next scoring
pass) so the new signal reaches the tiers.

Since 2026-10-05 that shared rule also (a) refuses a match whose roster middle
name contradicts the owner's middle initial and (b) re-evaluates leads already
carrying the enricher's own stamp: a middle-name conflict clears it, presence
refreshes it, and absence from a roster the sidecar judges healthy marks the
booking released_or_transferred (custody_ended), unless the stay was 60 days or
more (a county roster cannot tell a release from a transfer to state prison:
the claim is kept) or the person is on the roster under a respelled first name
(jail_matching). The dry run reports those counts too. The roster fetch honours
the dry run: the sidecar diff and the roster-size log are only committed with
--apply (same fix as the pipeline's 2026-09-29 DRY-RUN SIDECAR BUG).

Politeness (owner decision): one request at a time, at least --interval seconds
apart (default 1.0), a normal client, free public pages only. A host that answers
401/403/429 or a WAF challenge page is left alone for the rest of the run. No
login, no click-through, no CAPTCHA handling.

Privacy: jail rosters list real people. This script prints COUNTS only. It never
prints, logs or saves a roster name, DOB or charge.

    python scripts/backfill_jail_rosters.py                   # dry run: sizes + would-match counts
    python scripts/backfill_jail_rosters.py --counties Cleveland,Transylvania,Lincoln,Laurens,Oconee
    python scripts/backfill_jail_rosters.py --apply           # writes the board

The dry run streams docs/listings.json.gz (constant memory, ~7s) and writes
nothing. --apply scopes its board read to the counties being matched (see the
2026-11-05 comment at its call site) and holds board_lock only around each
checkpoint batch's own write, not the match+hydrate work before it (see the
2026-12-22 fix at the same call site) -- it no longer needs to run as the
ONLY board process, though a contended host still slows the write step down.

MEMORY: --apply scans the board ONCE PER CHECKPOINT BATCH (15 counties at a
time, see STREAMING_FIX_MARKER at its call site), never holding more than one
batch's worth of validated Listing rows at once. The old "needs ~2.8GB"
estimate (2026-11-05) is retired -- it described a since-removed single
up-front scan that held every targeted county's rows for the whole run, and
it was already 8.5x stale by 2026-12-22 (board growth + per-row raw payload
growth from enrichers landed since) when it reached 24GB on a 24GB Mac.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.patch_identity import owner_unconfirmed_for_person_lookup  # noqa: E402
from foreclosure_scraper.enrichment_jail_bookings import (  # noqa: E402
    ROSTERS,
    _hydrate_tyler_hits,
    _is_own_same_county_stamp,
    _load_roster_guarded,
    _long_stay_days,
    _name_parts,
    _norm_key,
    _owner_of,
    _owner_still_supports_match,
    _pick_hit,
    _plain_county,
    _roster_candidates,
    match_cross_county,
    match_rosters,
)
from foreclosure_scraper.jail_matching import spelling_variants, variant_candidate  # noqa: E402
from foreclosure_scraper.scrapers.national.jail_bookings import CITIZEN_CONNECT_BASE  # noqa: E402

BOARD_GZ = REPO / "docs" / "listings.json.gz"
# Lowered from 1.0 to 0.4 on 2026-12-19: live-tested (dry run, --interval 0.4)
# across 14 counties / 8 distinct vendor hosts (zuercher, p2c_jqgrid,
# citizen_connect, tyler_inmate_inquiry, p2c_centralsquare, mcso_json) --
# 57 real requests, zero hosts pushed back. Marion SC (cms.revize.com) has a
# confirmed, repeated, CURRENT 429 history and is excluded from that test and
# from this faster default: see _HOST_INTERVAL_OVERRIDES below, which pins it
# to the OLD 1.0s pace regardless of this constant.
MIN_INTERVAL = 0.4                       # seconds between requests, process-wide
# Hosts that keep their own (slower) pace even as MIN_INTERVAL above drops.
# cms.revize.com (Marion SC) 429s repeatedly and currently -- never tested at
# the faster default, never sped up here.
_HOST_INTERVAL_OVERRIDES = {"cms.revize.com": 1.0}
BLOCK_STATUS = (401, 403, 429)           # login wall / forbidden / rate limit
# Counties per write checkpoint in the --apply match+write phase. _patch_parts_in_place()
# scans every part file regardless of patch count (measured live 2026-12-15 against this
# board: ~89s for an empty patch set), so checkpointing every single county (75 of them)
# would cost over an hour in write overhead alone. 15 bounds that to ~5 checkpoints
# (under 8 minutes total) while capping the worst case -- a hang or crash partway through
# the last batch -- at losing at most one batch's counties instead of the whole run's.
_CHECKPOINT_BATCH = 15
# WAF challenge pages only. Deliberately not the bare word "captcha": ordinary
# app pages embed reCAPTCHA widgets on forms that never gate the roster JSON.
CHALLENGE = re.compile(r"just a moment|attention required|access denied|px-captcha|"
                       r"captcha-delivery|awswaf|verify you are human|unusual traffic", re.I)


# ---- polite HTTP: one at a time, spaced, stop a host that pushes back --------

class HostBlocked(Exception):
    pass


class Gate:
    """Spaces every request and remembers which hosts told us to stop.

    One shared `interval` (process-wide) because `fetch_rosters` below is
    strictly sequential -- never two hosts in flight at once -- so a single
    "time since the last request, any host" clock paces everything correctly.
    `host_intervals` is the one exception: a host listed there (e.g. Marion
    SC's cms.revize.com, which 429s repeatedly) gets its OWN, usually slower,
    minimum spacing against that same shared clock instead of `interval`, so
    lowering the global default never speeds that host up too."""

    def __init__(self, interval: float = MIN_INTERVAL, clock=time.monotonic,
                 sleep=asyncio.sleep, host_intervals: dict[str, float] | None = None):
        self.interval = interval
        self.host_intervals = dict(_HOST_INTERVAL_OVERRIDES if host_intervals is None
                                   else host_intervals)
        self._clock, self._sleep = clock, sleep
        self._last: float | None = None
        self._lock = asyncio.Lock()
        self.blocked: dict[str, str] = {}      # host -> why
        self.requests = 0

    async def pace(self, host: str) -> None:
        if host in self.blocked:
            raise HostBlocked(f"{host}: {self.blocked[host]}")
        interval = self.host_intervals.get(host, self.interval)
        async with self._lock:
            if self._last is not None:
                wait = interval - (self._clock() - self._last)
                if wait > 0:
                    await self._sleep(wait)
            self._last = self._clock()
            self.requests += 1

    def judge(self, host: str, resp) -> None:
        code = getattr(resp, "status_code", 200)
        reason = f"HTTP {code}" if code in BLOCK_STATUS else None
        if reason is None:
            try:
                ctype = str(resp.headers.get("content-type") or "").lower()
                if "json" not in ctype and CHALLENGE.search((resp.text or "")[:200_000]):
                    reason = "challenge page"
            except Exception:  # noqa: BLE001 - a response we cannot inspect is not a block
                reason = None
        if reason:
            self.blocked[host] = reason


def _polite_class(real_cls, gate: Gate):
    class _Polite:
        def __init__(self, *a, **k):
            self._s = real_cls(*a, **k)

        async def __aenter__(self):
            await self._s.__aenter__()
            return self

        async def __aexit__(self, *exc):
            return await self._s.__aexit__(*exc)

        async def _req(self, method: str, url: str, *a, **k):
            host = urlsplit(url).netloc
            await gate.pace(host)
            resp = await getattr(self._s, method)(url, *a, **k)
            gate.judge(host, resp)
            return resp

        async def get(self, url, *a, **k):
            return await self._req("get", url, *a, **k)

        async def post(self, url, *a, **k):
            return await self._req("post", url, *a, **k)

        def __getattr__(self, name):           # cookies, headers, close ...
            return getattr(self._s, name)

    return _Polite


@contextlib.contextmanager
def polite_curl_cffi(gate: Gate):
    """Route every curl_cffi AsyncSession the roster adapters open through the gate.
    The adapters import AsyncSession inside each call, so patching the module
    attribute reaches all of them without editing them."""
    import curl_cffi.requests as ccr
    real = ccr.AsyncSession
    ccr.AsyncSession = _polite_class(real, gate)
    try:
        yield
    finally:
        ccr.AsyncSession = real


def roster_host(vendor: str, target: str) -> str:
    """The network host a roster entry talks to (the key Gate.blocked uses)."""
    if vendor == "zuercher":
        return f"{target}.zuercherportal.com"
    if vendor == "citizen_connect":
        return urlsplit(CITIZEN_CONNECT_BASE).netloc
    if vendor == "p2c_centralsquare":
        return urlsplit(target.partition("|")[0]).netloc
    return urlsplit(target).netloc             # p2c_jqgrid, tyler_inmate_inquiry


# ---- board scan (read-only, constant memory) ---------------------------------

def lookup_rows(board):
    """The board rows a jail lookup may read: every row except those the shared person-lookup
    rule leaves out (patch_identity.owner_unconfirmed_for_person_lookup: a demolition-permit
    row whose owner is not confirmed against the parcel record). Used by the preview scan, the
    apply pass and the cross-county pass alike, so none of them can match such a row."""
    for rec in iter_board_rows(board):
        if isinstance(rec, dict) and owner_unconfirmed_for_person_lookup(rec):
            continue
        yield rec


def scan_board(rows, wanted: set) -> dict:
    """Per roster county: leads, person-owned leads not yet flagged, a Counter of
    their normalised (last, first) keys, the owner strings behind each key (for
    the middle-name gate), and the leads already carrying the enricher's own
    stamp (for the re-evaluation preview). Uses the pipeline's own owner / county
    / name helpers on a light stand-in, so the counts follow the real match rule."""
    out = {k: {"leads": 0, "eligible": 0, "keys": Counter(), "owners": {},
               "stamped": []} for k in wanted}
    for r in rows:
        v = SimpleNamespace(state=r.get("state"), county=r.get("county"),
                            raw=r.get("raw"), defendant=r.get("defendant"))
        s = out.get((v.state, _plain_county(v)))
        if s is None:
            continue
        s["leads"] += 1
        parts = _name_parts(_owner_of(v) or "")
        jbk = v.raw.get("jail_booking") if isinstance(v.raw, dict) else None
        if jbk:
            if parts and _is_own_same_county_stamp(v, jbk) and _owner_still_supports_match(v):
                s["stamped"].append((_norm_key(*parts), _owner_of(v),
                                     bool(jbk.get("left_roster_detected_at")), _stamp_dates(jbk)))
            continue
        if parts:
            key = _norm_key(*parts)
            s["eligible"] += 1
            s["keys"][key] += 1
            s["owners"].setdefault(key, Counter())[_owner_of(v)] += 1
    return out


def _stamp_dates(jbk: dict) -> dict:
    """The stamp's own booking facts the shared stay / spelling-drift rules read (no name)."""
    return {k: jbk.get(k) for k in ("arrest_date", "roster_dob", "roster_age",
                                    "last_confirmed_on_roster", "left_roster_detected_at")}


def would_match(scan_entry: dict, index: dict) -> int:
    """Leads the shared rule would flag: on the roster AND not a middle-name conflict."""
    owners = scan_entry.get("owners") or {}
    total = 0
    for k, n in scan_entry["keys"].items():
        if k not in index:
            continue
        if k not in owners:                          # older scan shape: no gate info
            total += n
            continue
        cands = _roster_candidates(index, k)
        total += sum(c for owner, c in owners[k].items() if _pick_hit(owner, cands)[1] != "conflict")
    return total


def reeval_preview(scan_entry: dict, index: dict, today=None) -> dict:
    """What re-evaluating already-flagged leads would do (counts only), by the same rules as
    enrichment_jail_bookings._reevaluate_stamp: a respelled first name on the roster is the same
    person, and an absence after a long stay is kept, not read as 'left the roster'."""
    out = {"rechecked": 0, "conflict_cleared": 0, "left_roster": 0, "long_stay_kept": 0,
           "name_variant": 0, "ambiguous_variant": 0}
    today = today or datetime.now(timezone.utc).date()
    healthy = bool(getattr(index, "healthy", False))
    for entry in scan_entry.get("stamped") or ():
        key, owner, already_ended = entry[:3]
        dates = entry[3] if len(entry) > 3 else {}
        out["rechecked"] += 1
        cands = _roster_candidates(index, key)
        if not cands and dates:
            found = spelling_variants(index, dates, key)
            if len(found) > 1:
                out["ambiguous_variant"] += 1
                continue
            if found:
                out["name_variant"] += 1
                cands = [variant_candidate(found[0], key)]
        if cands:
            out["conflict_cleared"] += _pick_hit(owner, cands)[1] == "conflict"
        elif healthy:
            if dates and _long_stay_days(dates, today) is not None:
                out["long_stay_kept"] += 1
            elif not already_ended:
                out["left_roster"] += 1
    return out


# ---- rosters -----------------------------------------------------------------

def new_booking_keys(usable: dict) -> set[tuple]:
    """(state, last, first) of every booking the roster history says is new this pass."""
    return {(state, last, first)
            for (state, _county), idx in usable.items()
            for (last, first), hit in idx.items() if hit.get("is_new_booking")}


def cross_county_candidates(rows, new_keys: set[tuple]) -> tuple[list[dict], Counter]:
    """One streamed pass over the board for the cross-county comparison.

    -> (rows whose owner has the same state, last and first name as a new booking,
        Counter of person-owner rows compared per (state, county)).
    Uses the pipeline's own name parsing (_owner_of, _name_parts, _norm_key), so a row is a
    candidate here exactly when match_cross_county's own index would find it. Bounded memory:
    only the candidate rows are kept.
    """
    from foreclosure_scraper.models import Listing
    cands: list[dict] = []
    compared: Counter = Counter()
    for rec in rows:
        if not isinstance(rec, dict) or rec.get("state") not in ("NC", "SC"):
            continue
        try:
            li = Listing.model_construct(**rec)
            parts = _name_parts(_owner_of(li) or "")
        except Exception:  # noqa: BLE001 - an unreadable row is skipped, as in the matcher
            continue
        if not parts:
            continue
        compared[(rec["state"], _plain_county(li))] += 1
        if (rec["state"], *_norm_key(*parts)) in new_keys:
            cands.append(rec)
    return cands, compared


def cross_county_read_records(compared: Counter, rosters_read: int, new_bookings: int, now=None) -> list[dict]:
    """One read record per county whose owners were compared with this pass's new bookings."""
    from foreclosure_scraper import read_records as RR
    out = []
    for (state, county), n in sorted(compared.items()):
        try:
            out.append(RR.make(["jail_booking_new"], state, county,
                               f"new bookings on {rosters_read} county jail rosters",
                               rows_compared=n, source_rows=new_bookings, read_at=now, valid_days=7,
                               evidence={"type": "lane_pass", "lane": "backfill_jail_rosters",
                                         "comparison": "cross_county", "rosters_read": rosters_read}))
        except ValueError:
            continue          # rows with no county, or one the matrix does not track
    return out


def roster_read_records(batch_keys, usable: dict, vendor_of: dict, scoped: list, now=None) -> list[dict]:
    """One read record per county of this batch whose roster came back healthy: the county,
    the roster vendor, when, how many board rows of that county were compared with it and how
    many people the roster listed. A roster the size check judges unhealthy (a partial page,
    an outage) gets none, so it credits nothing."""
    from foreclosure_scraper import read_records as RR
    per_county = Counter(((li.state or ""), (li.county or "").replace(" County", "").strip().title())
                         for li in scoped)
    out = []
    for key in batch_keys:
        idx = usable.get(key)
        if not idx or not getattr(idx, "healthy", False):
            continue
        try:
            out.append(RR.make(["jail_booking"], key[0], key[1], f"jail roster ({vendor_of.get(key, 'unknown')})",
                               rows_compared=per_county.get(key, 0), source_rows=len(idx), read_at=now,
                               valid_days=7, evidence={"type": "lane_pass", "lane": "backfill_jail_rosters"}))
        except ValueError:
            continue          # a roster for a jurisdiction the matrix does not track
    return out


def select_rosters(names: str | None) -> list[tuple]:
    if not names:
        return list(ROSTERS)
    want = {n.strip().lower() for n in names.split(",") if n.strip()}
    picked = [e for e in ROSTERS if e[1].lower() in want]
    unknown = want - {e[1].lower() for e in picked}
    if unknown:
        raise SystemExit(f"unknown roster county: {', '.join(sorted(unknown))}. "
                         f"Valid: {', '.join(sorted(e[1] for e in ROSTERS))}")
    return picked


async def fetch_rosters(entries: list[tuple], gate: Gate, dry_run: bool = False) -> dict:
    """Fetch each roster once, sequentially. -> {(state, county): {index, blocked}}.
    A roster whose host already pushed back is not asked again. `dry_run` keeps
    the jail_roster_history sidecar uncommitted (see _load_roster_guarded).

    Goes through _load_roster_guarded, not the bare _load_roster, because this loop is
    sequential: a single vendor that hangs instead of raising (confirmed live twice for
    NC Carteret before it was even wired in -- "carteret-confirmed-hang-twice", same
    stuck-single-TCP-connection signature as the Aiken SC incident _load_roster_guarded's
    own docstring describes) would otherwise block every county after it forever, not just
    fail its own fetch. Found live 2026-12-15: 20/20 nightly --apply runs since 2026-11-25
    timed out at the 7200s ceiling with rows_changed null every time, because the loop never
    got past Carteret to reach the write step at all."""
    out: dict = {}
    for state, county, vendor, target in entries:
        host = roster_host(vendor, target)
        key = (state, county)
        if host in gate.blocked:
            out[key] = {"index": {}, "blocked": gate.blocked[host]}
            continue
        _k, index = await _load_roster_guarded(state, county, vendor, target, dry_run=dry_run)
        out[key] = {"index": index, "blocked": gate.blocked.get(host)}
    return out


def _note(size: int, blocked: str | None, eligible: int) -> str:
    if blocked:
        return f"BLOCKED ({blocked}); host left alone"
    if not eligible:
        return "no eligible leads, roster not fetched"
    if not size:
        return "EMPTY: unreachable, blocked or nobody in custody"
    return ""


def report(entries, scan, rosters) -> list[str]:
    head = f"{'county':<16}{'vendor':<22}{'leads':>8}{'person':>9}{'roster':>8}{'would match':>13}"
    lines = [head, "-" * len(head)]
    total = 0
    rejected = 0
    pre = {"rechecked": 0, "conflict_cleared": 0, "left_roster": 0, "long_stay_kept": 0,
           "name_variant": 0, "ambiguous_variant": 0}
    unhealthy = 0
    for state, county, vendor, _t in entries:
        s = scan[(state, county)]
        r = rosters.get((state, county))
        size = len(r["index"]) if r else 0
        wm = would_match(s, r["index"]) if r else 0
        total += wm
        if r and r["index"]:
            rejected += sum(n for k, n in s["keys"].items() if k in r["index"]) - wm
            for k, v in reeval_preview(s, r["index"]).items():
                pre[k] += v
            unhealthy += not getattr(r["index"], "healthy", False)
        lines.append(f"{state + ' ' + county:<16}{vendor:<22}{s['leads']:>8,}{s['eligible']:>9,}"
                     f"{(f'{size:,}' if r else '-'):>8}{wm:>13,}  "
                     f"{_note(size, r['blocked'] if r else None, s['eligible'] or len(s['stamped']))}".rstrip())
    lines.append(f"\nleads that would be flagged: {total:,}   (roster = distinct names in custody)")
    lines.append(f"name matches refused (middle-name conflict): {rejected:,}")
    lines.append(f"already-flagged leads re-checked: {pre['rechecked']:,}; would clear "
                 f"{pre['conflict_cleared']:,} (middle-name conflict), would mark "
                 f"{pre['left_roster']:,} left the roster (kept as a possible transfer to prison "
                 f"after a 60+ day stay: {pre['long_stay_kept']:,}; found under a respelled first "
                 f"name: {pre['name_variant']:,}; ambiguous: {pre['ambiguous_variant']:,}); fetched "
                 f"rosters not trusted for 'left the roster' (empty/small/no history): {unhealthy:,}")
    return lines


# ---- run ---------------------------------------------------------------------

def _patch_parts_in_place(docs: Path, patches: dict, dry_run: bool = False) -> dict:
    """Patch specific board rows IN PLACE, one part file at a time, preserving every part's
    existing row count exactly -- never re-chunks, so it can never self-overwrite a part it
    hasn't finished reading.

    web_artifact.patch_existing_rows() routes through board_parts.write_parts(), which
    re-splits the ENTIRE board's row stream into fresh part boundaries sized from
    run_meta.json's current rows_per_part hint. This board's parts are NOT uniformly sized
    (an earlier chunk-size change left early parts at ~18,000 rows and later ones at 12,500 --
    found live 2026-11-06, docs/run_meta.json board_parts.rows_per_part=12500 while
    docs/board.manifest.json shows parts 000-024ish at 18,000ish and 025-027 at 12,500). Any
    single hint_rows value write_parts() is given is therefore "wrong" for part of the board:
    writing new output using that one size produces boundaries that drift from the OLD ones as
    the stream progresses, and since write_parts() writes new parts into the SAME directory and
    NAMES it is still reading the old board FROM (no staging directory, no atomic whole-set
    swap), a drifted boundary means the writer overwrites an old part file before the reader
    has finished consuming it -- corrupting the read mid-stream. Reproduced twice, identically
    (same broken byte sizes both times), confirming it is deterministic, not a race with
    another process. Recovered both times from backups/listings_YYYYMMDD_HHMMSS_parts/ +
    board_manifest.py --rebuild.

    This sidesteps the whole hazard: each part is read, patched, and (if anything in it
    changed) written back to ITS OWN existing filename with ITS OWN existing row count --
    zero re-chunking, so old and new boundaries are always identical and nothing is ever read
    and written through the same path in the same pass. Parts with no match are left
    byte-for-byte untouched. Caller must hold the board lock and must call
    web_artifact.reseal_board(docs, resplit=False) afterward (resplit=False never calls
    write_parts(), so it cannot hit this same hazard) to bring the manifest's per-part
    size/sha256 in line with whatever actually changed.

    UNSAFE-IDENTITY GUARD (2026-11-06, found live on Guilford NC): Listing.dedupe_key() falls
    back to f"url:{source_url}" when a row has no parcel_id/street_address/case_number. That
    fallback is NOT a per-listing identity -- a generic portal-root source_url
    (https://bcpwa.ncptscloud.com/, seen live) is shared by thousands of unrelated rows across
    MANY counties. A single Guilford lead matched this way caused its raw['jail_booking'] patch
    to apply to 11,032 other rows across 6 other counties when this function matched by
    dedupe_key() across the whole board, exactly as designed -- the bug was the key itself being
    unsafe, not the matching logic. Any patch keyed by a bare `url:` fallback is therefore
    dropped here before it can touch a single row, and reported back separately so the caller
    can see what was skipped and why, rather than it silently vanishing or silently bleeding."""
    from foreclosure_scraper import board_parts as _bp
    from foreclosure_scraper.models import Listing as _Listing
    from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS
    row_enc = json.JSONEncoder(ensure_ascii=False, default=str)
    unsafe_identity_skipped = [k for k in patches if k.startswith("url:")]
    if unsafe_identity_skipped:
        patches = {k: v for k, v in patches.items() if not k.startswith("url:")}
    remaining = set(patches.keys())
    touched: list[tuple[str, int]] = []
    applied = 0
    dup_keys: set = set()
    for fp in _bp.list_part_files(docs):
        blobs: list[bytes] = []
        changed = False
        for text in _bp.iter_gz_rows(fp, want_text=True):
            rec = json.loads(text)
            key = None
            if isinstance(rec, dict):
                light = _Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})
                try:
                    key = light.dedupe_key()
                except Exception:  # noqa: BLE001 - too malformed to key is simply unmatched
                    key = None
            if key is not None and key in patches:
                if key not in remaining:
                    dup_keys.add(key)  # same identity on >1 row -- apply to every match, log it
                remaining.discard(key)
                update = patches[key]
                raw_update = update.get("raw")
                if isinstance(raw_update, dict):
                    raw = rec.get("raw")
                    if not isinstance(raw, dict):
                        raw = {}
                        rec["raw"] = raw
                    raw.update(raw_update)
                for field, value in update.items():
                    if field != "raw":
                        rec[field] = value
                blobs.append(row_enc.encode(rec).encode("utf-8"))
                changed = True
                applied += 1
            else:
                blobs.append(text.encode("utf-8"))
        if changed:
            touched.append((fp.name, len(blobs)))
            if not dry_run:
                data = _bp.gzip_array(blobs)
                _bp.atomic_write_bytes(fp, data)
    return {"touched_parts": touched, "applied": applied,
            "not_found": sorted(remaining), "duplicate_key_matches": len(dup_keys),
            "unsafe_identity_skipped": unsafe_identity_skipped}


async def _amain(args) -> int:
    entries = select_rosters(args.counties)
    wanted = {(s, c) for s, c, _v, _t in entries}
    try:
        scan = scan_board(lookup_rows(args.board), wanted)
    except FileNotFoundError:
        print(f"board file not found: {args.board}", file=sys.stderr)
        return 2
    # A county is fetched for new matches OR to re-check leads already flagged.
    need = [e for e in entries
            if scan[(e[0], e[1])]["eligible"] > 0 or scan[(e[0], e[1])]["stamped"]]
    gate = Gate(args.interval)
    rest = REPO / "data" / "jail_rosters_rested_hosts.txt"
    if rest.exists():  # hosts that refused earlier runs: never asked again
        for ln in rest.read_text().splitlines():
            host, _, why = ln.strip().partition(" ")
            if host and not host.startswith("#"):
                gate.blocked[host] = "rested: " + why
    with polite_curl_cffi(gate):
        rosters = await fetch_rosters(need, gate, dry_run=not args.apply)
    print("\n".join(report(entries, scan, rosters)))
    print(f"requests sent: {gate.requests}   hosts that pushed back: {len(gate.blocked)}")

    if not args.apply:
        print("\nDRY RUN: nothing written. Re-run with --apply (as the only board process).")
        return 0

    usable = {k: v["index"] for k, v in rosters.items() if v["index"]}
    if not usable:
        print("\nno roster returned any rows; nothing to apply.")
        return 1
    from foreclosure_scraper import board_db
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows, reseal_board
    # BOARD_DB owns docs/: writing its part files directly would be erased by the next export
    # (and reseal_board refuses), so the patches go to the database instead.
    routed = board_db.routes(REPO / "docs")
    # Scoped, streamed load: only the counties actually being matched this run are ever
    # validated into Listing objects -- never the whole board. load_board()+write_artifact()
    # used to sit here; on this board's current size that took 10+ minutes just to load (empirically
    # timed 2026-11-05 -- 13+ min and still running, memory-bounded but far too slow for a
    # one-county fix), and both real --apply attempts that hit it never reached the write step
    # at all.
    #
    # FOUND 2026-11-23: no wait= here meant an instant BoardLockBusy crash (losing the whole
    # 792-request fetch) any time backfill_incarceration's own 5-minute relaunch cycle happened
    # to hold the lock -- 3/3 real --apply attempts lost this way in a row. incarceration's own
    # acquisition already uses wait=1800, poll=10 for exactly this reason; match it here.
    #
    # BATCHED CHECKPOINTING (2026-12-15): the fetch loop is now bounded (fetch_rosters ->
    # _load_roster_guarded, 120s/county -- see its own call site comment), but a single
    # all-counties-at-once match+write at the end was still one point of failure for anything
    # AFTER the fetch, and it is exactly what turned the Carteret hang into 20/20 nightly runs
    # with rows_changed null: the ~68 counties that fetched fine before the hang were sitting in
    # memory, matched against nothing, because the single write never ran. Writing in
    # _CHECKPOINT_BATCH-sized groups instead of one lump at the end means a failure after the
    # fetch (a hydrate error, an OOM, a kill -9) can cost at most one batch's counties, not the
    # whole run's -- see _CHECKPOINT_BATCH's own comment for why this is batched rather than
    # literally per-county.
    #
    # LOCK SCOPE FIX (2026-12-22): this used to hold board_lock around the WHOLE block below --
    # the board scan, every batch's match_rosters() (CPU) AND _hydrate_tyler_hits() (network,
    # one HTTP call per matched row, politely paced), not just the write. Caught live on VM3:
    # a run held the lock 23 minutes while other writers (gis_fill, fl_co_deed_ref, lien_stack)
    # sat in BoardLockBusy the whole time, same mistake a VM1 sync script made the same day.
    # The scan is a pure read (iter_board_rows never needs the writer lock, same as every
    # streaming backfill in this codebase); match+hydrate need no lock either. Only
    # patch_existing_rows()/_patch_parts_in_place() -- the actual write -- needs board_lock,
    # acquired and released PER BATCH so a slow hydrate never blocks another writer.
    #
    # STREAMING_FIX_MARKER 2026-12-22 (owner-reported OOM): this used to build ONE
    # scoped_by_county dict up front -- a single board scan that validated every row from
    # EVERY usable county (84 counties max) into a full Listing before any batch ran, and
    # never freed a county's rows once its batch had already been matched+written. On the
    # real Mac board that reached 24GB RSS on a 24GB machine (pid 92230, 2026-12-22 01:33
    # UTC) and pushed swap from 6GB to 10GB before the owner killed it -- 8.5x this script's
    # own 2026-11-05 "~2.8GB" estimate, now stale as the board and its per-row raw payload
    # (gis/vision/comps/etc. from enrichers landed since) have both grown. The lock-scope
    # commit just above (3b836b5f8) only moved where board_lock sits; it changed nothing
    # about this part -- confirmed via `git show 3b836b5f8`, scoped_by_county's construction
    # is byte-for-byte what it was before, just previously indented one level deeper inside
    # the old lock. tracemalloc measurement of just the scan+validate step (see
    # tests/test_backfill_jail_rosters.py for the real-board measurement) is in this commit's
    # message. Fix: scan the board ONCE PER BATCH instead of once for every county -- at most
    # _CHECKPOINT_BATCH (15) counties' Listings are ever alive at a time, and they are freed
    # (go out of scope) before the next batch's scan starts. Costs len(county_keys)/15 board
    # scans instead of 1 (6 on the real 84-county ROSTERS list); iter_board_rows() streams at
    # constant memory either way, so this trades a few extra seconds of I/O for a bounded peak.
    county_keys = list(usable.keys())  # fetch_rosters' own ROSTERS order, preserved in `usable`
    totals = Counter()
    read_records: list[dict] = []      # one per county whose roster was read and compared this pass
    vendor_of = {(s_, c_): v_ for s_, c_, v_, _t in entries}
    touched_parts: set[tuple[str, int]] = set()
    not_found: set = set()
    unsafe_identity_skipped: list[str] = []
    scanned = 0
    scoped_count = 0

    for start in range(0, len(county_keys), _CHECKPOINT_BATCH):
        batch_keys = county_keys[start:start + _CHECKPOINT_BATCH]
        batch_key_set = set(batch_keys)
        scoped: list[Listing] = []
        for rec in lookup_rows(args.board):
            if start == 0:  # `scanned` reports board size once, not once per batch's own pass
                scanned += 1
            key = (rec.get("state"), (rec.get("county") or "").replace(" County", "").strip().title())
            if key not in batch_key_set:
                continue
            try:
                scoped.append(Listing.model_validate(rec))
            except Exception:
                continue  # unparseable row -- not this script's job to fix, skip it
        scoped_count += len(scoped)
        if not scoped:
            continue
        before = {id(li): copy.deepcopy(li.raw) for li in scoped}
        gate_stats: dict = {}
        matched = match_rosters(scoped, {k: usable[k] for k in batch_keys}, stats=gate_stats)
        batch_records = roster_read_records(batch_keys, usable, vendor_of, scoped)
        # Gaston's grid has no booking date or charges; pull them for matched rows only.
        with polite_curl_cffi(gate):
            hydrated = await _hydrate_tyler_hits(matched)
        totals["matched"] += len(matched)
        totals["hydrated"] += hydrated
        totals["rejected"] += gate_stats.get("middle_conflict_rejected", 0)
        totals["rechecked"] += sum(v for k, v in gate_stats.items() if k.startswith("reeval_"))
        totals["cleared"] += gate_stats.get("reeval_conflict_cleared", 0)
        totals["ended"] += gate_stats.get("reeval_left_roster", 0)
        totals["kept"] += gate_stats.get("reeval_long_stay_kept", 0)
        totals["restored"] += gate_stats.get("reeval_long_stay_restored", 0)
        # _patch_parts_in_place() (like web_artifact.patch_existing_rows(), see its own
        # docstring) MERGES a raw update into the on-disk row rather than replacing it, so a
        # key simply ABSENT from the patch is left exactly as it was -- it can never express
        # "delete this key". match_rosters() clears a stale match via li.raw.pop("jail_booking",
        # None) / .pop("incarceration", None) (a middle-name conflict, or falling off a roster
        # the sidecar trusts): that key is then MISSING from li.raw, not merely falsy, so a bare
        # {"raw": li.raw} patch silently fails to clear it on disk -- confirmed live 2026-12-10
        # by test_apply_writes_when_only_an_existing_conflict_was_cleared, which this fixes.
        # backfill_jail_bookings_owner_match.py already solved this the same way: carry a
        # cleared key forward as an explicit None rather than letting it go missing.
        # Only the keys this run changed: both writers merge, and sending the whole raw as
        # loaded would revert what another writer put there since.
        def _raw_patch(li, _before=before):
            old, new = _before.get(id(li)) or {}, li.raw or {}
            raw = {k: v for k, v in new.items() if k not in old or old[k] != v}
            raw.update({k: None for k in old if k not in new})
            return raw
        # A refreshed last_confirmed_on_roster date alone is not worth a board write.
        patches = {li.dedupe_key(): {"raw": _raw_patch(li)}
                   for li in scoped if li.raw != before.get(id(li))}
        if not patches:
            read_records.extend(batch_records)       # compared, nothing to change: still a read
            continue
        with board_lock(REPO, owner="backfill_jail_rosters", wait=1800, poll=10):
            if routed:
                result = patch_existing_rows(
                    patches, {"backfill_jail_rosters": len(patches)}, docs_dir=REPO / "docs")
                totals["not_found"] += result["not_found"]       # a count, not the keys
            else:
                result = _patch_parts_in_place(REPO / "docs", patches, dry_run=False)
                touched_parts.update(result["touched_parts"])
                not_found.update(result["not_found"])
        totals["applied"] += result["applied"]
        totals["duplicate_key_matches"] += result["duplicate_key_matches"]
        unsafe_identity_skipped.extend(result["unsafe_identity_skipped"])
        print(f"  checkpoint: counties {start + 1}-{start + len(batch_keys)}/"
              f"{len(county_keys)}: patched {result['applied']:,} row(s)")
        read_records.extend(batch_records)           # only after this batch's save went through

    # CROSS-COUNTY COMPARISON (2026-12-22). Each roster's "new booking" marks are used up by the
    # fetch above: the roster history records them, so the next pass no longer sees them as new.
    # The full pipeline compares them with every owner on the board (match_cross_county, which
    # writes raw.jail_booking_new); this lane never did, so since it took over the hourly reads
    # every cross-county detection was lost. Same matcher, unchanged, on the few rows whose owner
    # shares a name with a new booking.
    healthy = sum(1 for idx in usable.values() if getattr(idx, "healthy", False))
    new_keys = new_booking_keys(usable)
    cands, compared = cross_county_candidates(lookup_rows(args.board), new_keys)
    cross_listings = []
    for rec in cands:
        try:
            cross_listings.append(Listing.model_validate(rec))
        except Exception:
            continue
    flagged = match_cross_county(cross_listings, usable)
    cross_ok = True
    cross_patches = {li.dedupe_key(): {"raw": {"jail_booking_new": li.raw["jail_booking_new"]}}
                     for li in flagged}
    cross_applied = 0
    if cross_patches:
        try:
            with board_lock(REPO, owner="backfill_jail_rosters", wait=1800, poll=10):
                if routed:
                    r = patch_existing_rows(cross_patches, {"backfill_jail_rosters_cross_county": len(cross_patches)},
                                            docs_dir=REPO / "docs")
                else:
                    r = _patch_parts_in_place(REPO / "docs", cross_patches, dry_run=False)
                    touched_parts.update(r["touched_parts"])
            cross_applied = r["applied"]
        except Exception as exc:  # noqa: BLE001 - the same-county work above is already saved
            cross_ok = False
            print(f"cross-county save FAILED: {type(exc).__name__}: {exc}")
    print(f"cross-county: {len(new_keys):,} new booking name(s) on {healthy} healthy roster(s); "
          f"{sum(compared.values()):,} person-owner rows compared in {len(compared)} counties; "
          f"{len(cands):,} same-name row(s); {len(flagged):,} with an agreeing middle name; "
          f"{cross_applied:,} saved")
    # Credit only a pass that had most of its rosters: a comparison against a handful is thin.
    if cross_ok and healthy * 2 >= len(usable):
        read_records.extend(cross_county_read_records(compared, healthy, len(new_keys)))
    totals["applied"] += cross_applied

    if read_records:
        # Proof for the gap matrix that these counties' rosters were read and compared with the
        # board in this pass (foreclosure_scraper.read_records). Counts only, no names.
        from foreclosure_scraper import read_records as RR
        try:
            # beside the board this run read (docs/ in production; a test's own folder in a test)
            held = RR.replace_latest(Path(args.board).parent / "read_records" / "jail_rosters.jsonl",
                                     read_records)
            print(f"read records: {len(read_records)} counties this pass, {held} held")
        except (OSError, ValueError) as exc:         # never fail the pass over its own receipt
            print(f"read records NOT written: {type(exc).__name__}: {exc}")

    print(f"\nscanned {scanned:,} board rows, {scoped_count:,} in the targeted counties; "
          f"flagged {totals['matched']:,} leads; hydrated {totals['hydrated']}; "
          f"refused {totals['rejected']:,} (middle-name conflict); "
          f"re-checked {totals['rechecked']:,}: "
          f"cleared {totals['cleared']:,}, marked left the roster {totals['ended']:,}, "
          f"kept after a long stay {totals['kept']:,}, "
          f"restored after a long stay {totals['restored']:,}")
    if not (totals["applied"] if routed else touched_parts):
        print("nothing matched or changed; board not rewritten.")
        return 0
    where = "the board database" if routed else f"{len(touched_parts):,} part file(s)"
    print(f"patched board: {totals['applied']:,} rows updated across "
          f"{where} "
          f"({totals['not_found'] if routed else len(not_found)}: not found, "
          f"{totals['duplicate_key_matches']:,} duplicate-key matches)")
    if unsafe_identity_skipped:
        print(f"  REFUSED {len(unsafe_identity_skipped)} match(es) with no stronger "
              f"identity than a shared source_url (would have bled across every other row "
              f"sharing that URL) -- not applied: {unsafe_identity_skipped}")
    for name, n in sorted(touched_parts):
        print(f"  rewrote {name} ({n:,} rows, same as before)")
    if not routed:                       # the database export writes its own manifest
        with board_lock(REPO, owner="backfill_jail_rosters", wait=1800, poll=10):
            reseal_board(REPO / "docs", resplit=False)
        print("manifest resealed")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the board (default: dry run)")
    ap.add_argument("--counties", help="comma-separated roster counties (default: all of ROSTERS)")
    ap.add_argument("--interval", type=float, default=MIN_INTERVAL,
                    help="minimum seconds between requests (default 1.0)")
    ap.add_argument("--board", type=Path, default=BOARD_GZ,
                    help="gzipped board to scan for the dry-run counts")
    return asyncio.run(_amain(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
