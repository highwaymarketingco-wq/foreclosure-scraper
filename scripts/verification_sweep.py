"""Per-listing verification sweep: the MAC side of the Mac -> VM verification hand-off.

Checks board claims live against their authoritative sources with the verifier modules in
src/foreclosure_scraper/verification/verifiers/ (auto-discovered), WITHOUT writing the board:

  1. ONE read-only stream of the board (board_stream.iter_board_rows(), ~300 MB peak). For
     each row and each verifier whose applies(row) is true, the row is a candidate when its
     ledger entry (found by the verifier's ledger_keys(): the property, or case id + property
     for a case-scoped verifier) is missing, past the verifier's TTL_DAYS (RETRY_DAYS for an unconfirmed
     answer), or was checked by another verifier VERSION. Candidates are ranked HOT -> WARM ->
     COLD, then the verifier's own priority(row) (the tax verifiers: the "2+ years and $500"
     flag first), then never-checked first, then oldest check, and only the top --max-rows per
     signal are kept (a bounded heap: memory does not grow with the backlog).
  2. Each candidate goes through its verifier's verify(row, Fetcher): http_client's per-host
     throttle plus VERIFY_HOST_MIN_INTERVAL_S (2.0 s) spacing per host (one slot for all
     qPayBill tenants: fetch.SHARED_BACKENDS), one row at a time, a per-row timeout, a global
     time budget (--budget-s). An answer about source health (a verifier's TRANSIENT_REASONS)
     is re-checked once at the end of the run after --defer-wait-s (run_checks: DEFERRAL).
  3. Every answer is merged into the cumulative ledger docs/handoff/verification/<signal>/
     (manifest + hash-bucketed shards; a not yet migrated ledger is the single file
     <signal>.json: verification/ledger.py LAYOUTS), saved every --save-every rows and at the
     end, merged with the copy on disk first so nothing is lost. A save rewrites only the
     shards whose entries changed.
  4. Only the ledger files are committed and pushed, both layouts' paths, removed ones
     included (ledger.publish_ledgers; HANDOFF_PUSH=0 skips git; sync with origin without a stash
     before the push). The VM's next run attaches the verdicts before scoring
     (verification/apply.py, wired in main.py's run_enrich_tail()).

A run lock (logs/.verification_sweep.lock) stops two sweeps from overlapping.

Compliance: verifiers only fetch free, no-login, no-CAPTCHA public pages. A walled source's
verifier (SC Public Index: ToS-restricted for automated querying; NC eCourts / NC SOS: the human
lane, verification_human_lane.py) never fetches and answers "wall".

Usage:
  uv run python scripts/verification_sweep.py --signal tax_lien --county Buncombe --max-rows 50
  uv run python scripts/verification_sweep.py --dry-run          # candidates only, no fetch
  uv run python scripts/verification_sweep.py --recheck-only     # after a VERSION bump
  HANDOFF_PUSH=0 uv run python scripts/verification_sweep.py ...  # write the ledger, skip git
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import heapq
import json
import os
import socket
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_parts import BoardIntegrityError  # noqa: E402
from foreclosure_scraper.board_stream import (  # noqa: E402
    detail_source, iter_board_rows, iter_board_rows_with_detail,
)
from foreclosure_scraper.verification import ledger as L  # noqa: E402
from foreclosure_scraper.verification.core import (  # noqa: E402
    iso_z, parse_ts, result, tier_of, tier_rank, utc_now,
)
from foreclosure_scraper.verification.fetch import (  # noqa: E402
    REST_HITS, Fetcher, load_resting_hosts)
from foreclosure_scraper.verification.registry import discover  # noqa: E402

RUN_LOCK = REPO / "logs" / ".verification_sweep.lock"

#: RESTING VERIFIERS (2026-12-23). A verifier whose source answers this machine with nothing but
#: source-health answers (source_refusing, fetch_failed, ...) rests, and while it rests its rows
#: are not selected, so they stop using up the round. VM1, tax_lien: Rutherford NC refused every
#: request, and 1,755 of each round's 2,000 rows were the same Rutherford rows, fetched twice a
#: round, round after round (6 confirmed answers in 76 minutes; 340,000 never-checked rows of
#: other counties never reached). The file is per machine and not tracked.
REST_FILE = REPO / "var" / "verify_resting.json"
#: hosts that stopped answering this machine (fetch.py HOST RESTS): finer than a verifier's rest,
#: so one dead county layer does not rest a verifier that covers many counties
HOST_REST_FILE = REPO / "var" / "verify_resting_hosts.json"
#: --auto-cap: the per-signal row caps this machine has worked up to (see next_caps)
CAPS_FILE = REPO / "var" / "verify_caps.json"
PUNCHLIST_STAMP = REPO / "var" / "verify_punchlist_last.stamp"
REST_BREAK_AFTER = 25                 # source-health answers in a row that end a verifier's round
REST_HOURS = (6, 24, 72, 168)         # 1st, 2nd, 3rd, later rests in a row


#: HELD SOURCES. Rows of these sources are not tax-verified before the date: nearly all are
#: current-cycle bills that are not due until January 15, so a verdict made earlier says "not
#: delinquent yet" and stops being true the day after (uniform samples, 2026-12-22: Greenville
#: 0 confirmed of 400, Greenwood 2 of 100). VM3's own loop for these two sources already waits
#: (scripts/vm3_tax_lien_verify_loop.sh, same env names); without the same wait here the general
#: sweep takes these 260,000 rows as soon as nothing ranks above them. A run that names a
#: source with --source is not held. 2026-12-29: both are now checked from the county LISTS
#: (scripts/sc_tax_list_check.py, run again after January 25), so Greenville's hold runs past that
#: run. Greenwood has no list newer than the one that made its claim, so it keeps January 16.
HELD_SOURCES = {
    "counties_generic.arcgis_distress.greenville_unpaid_tax_parcels":
        ("tax_lien", "TAX_VERIFY_GREENVILLE_NOT_BEFORE", "2027-02-28"),
    "counties_sc.greenwood_corebtpay_delinquent_tax":
        ("tax_lien", "TAX_VERIFY_GREENWOOD_NOT_BEFORE", "2027-01-16"),
}


def held_sources(now: datetime | None = None) -> dict:
    """{source: signal} for the sources still held at `now`."""
    day = (now or utc_now()).strftime("%Y-%m-%d")
    return {src: sig for src, (sig, env, default) in HELD_SOURCES.items()
            if day < (os.environ.get(env) or default)}


def load_caps(path: Path, signals, start: int, top: int) -> dict:
    """{signal: cap} for this run: the saved cap, kept inside [start, top]; start when none."""
    try:
        saved = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        saved = {}
    out = {}
    for sig in signals:
        try:
            out[sig] = max(start, min(top, int(saved.get(sig, start))))
        except (TypeError, ValueError):
            out[sig] = start
    return out


def next_caps(caps: dict, planned: dict, tallies: dict, refused: set, start: int, top: int) -> dict:
    """The caps for the next run. A signal steps up (double, to `top`) ONLY after a round that
    filled its cap, checked every planned row inside the time budget and saw no refusal: no
    source-health answer at all, no verifier or host sent to rest. A verifier or host sent to
    rest halves it (not below `start`). Anything else, a passing source-health answer included,
    leaves it alone."""
    out = dict(caps)
    for sig, cap in caps.items():
        t = tallies.get(sig) or {}
        if sig in refused or t.get("left_for_a_resting_source") \
                or t.get("left_for_a_resting_host"):
            out[sig] = max(start, cap // 2)
        elif (planned.get(sig, 0) >= cap and t.get("checked", 0) >= cap
              and not t.get("deferred") and not t.get("signal_error")
              and not t.get("budget_stop")):
            out[sig] = min(top, cap * 2)
    return out


def save_caps(path: Path, caps: dict) -> None:
    try:
        try:                                  # keep the signals this run did not sweep
            old = json.loads(Path(path).read_text())
            caps = {**(old if isinstance(old, dict) else {}), **caps}
        except (OSError, ValueError):
            pass
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(caps, indent=1, sort_keys=True))
        os.replace(tmp, path)
    except OSError as exc:
        print(f"!! could not save {path}: {exc}", flush=True)


def _rest_state(path: Path) -> dict:
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_resting(path: Path = REST_FILE, now: datetime | None = None) -> dict:
    """{verifier name: its rest entry} for every verifier resting at `now`."""
    now = now or utc_now()
    out = {}
    for name, e in _rest_state(path).items():
        until = parse_ts((e or {}).get("until"))
        if until is not None and until > now:
            out[name] = e
    return out


def note_round(path: Path, tripped: dict, answered: set, now: datetime | None = None) -> dict:
    """Save what this round showed. tripped: {verifier name: last source-health reason} for
    verifiers that gave REST_BREAK_AFTER such answers in a row: each rests, longer every time in a
    row. answered: verifiers that gave any other answer: their count starts over. Returns the
    rests set now."""
    now = now or utc_now()
    state = _rest_state(path)
    new = {}
    changed = False
    for name in answered:
        if name not in tripped and name in state:
            del state[name]
            changed = True
    for name, reason in tripped.items():
        trips = int((state.get(name) or {}).get("trips") or 0) + 1
        hours = REST_HOURS[min(trips, len(REST_HOURS)) - 1]
        state[name] = new[name] = {"until": iso_z(now + timedelta(hours=hours)), "trips": trips,
                                   "hours": hours, "reason": reason, "set_at": iso_z(now),
                                   "host": socket.gethostname()}
    if new or changed:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(path) + ".tmp")
            tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
            os.replace(tmp, path)
        except OSError as exc:      # the rest is a saving of work, never worth failing the run
            print(f"!! could not save {path}: {exc}", flush=True)
    return new


def _ident(led, rec: dict) -> str:
    """The address identity of a row in the sweep's queue: '' (one slot per ledger key) except in
    an address-scoped ledger, where two house-numbered addresses of one parcel are two checks."""
    return L.address_slot(rec.get("street_address")) if led.address_scoped else ""


#: Slots of a round kept for HOT/WARM rows whose last answer was "unconfirmed" and is due for
#: another try. 9,548 such WARM tax rows were due on 2026-12-23 and mostly failed again, filling
#: whole rounds ahead of 69,899 never-checked COLD rows. At most this many (and at most a tenth
#: of the round) are taken per round; they still back off by the verifier's own retry days.
RETRY_SLOTS = int(os.environ.get("SWEEP_RETRY_SLOTS", "200"))


#: Which verifiers this machine sweeps, when a source is given to exactly one machine.
#: var/verify_ownership.json (per machine, never synced): {"only": [names]} = this machine
#: selects rows of these verifiers and no others; {"not": [names]} = it selects every
#: verifier's rows but these. Absent file = it owns everything (one-machine behaviour).
#: A row of a verifier this machine does not own is counted "not_owned_here" and never
#: selected, so two machines given complementary files cannot both ask one county's site.
#: This is ownership only: it is not a way to send a source that refuses one machine through
#: another (a refused source rests where it is: REST_FILE).
OWNERSHIP_FILE = REPO / "var" / "verify_ownership.json"


def load_ownership(path: Path | None = None) -> dict:
    """{"only": frozenset} or {"not": frozenset} or {} (owns everything). A file that cannot be
    read, or that names both lists, raises: guessing ownership could double a county's load."""
    path = OWNERSHIP_FILE if path is None else path
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or (("only" in data) == ("not" in data)):
        raise ValueError(f"{path}: must hold exactly one of 'only' or 'not'")
    key = "only" if "only" in data else "not"
    names = data[key]
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise ValueError(f"{path}: '{key}' must be a list of verifier names")
    return {key: frozenset(names)}


#: Rows to check before everything else, per signal, by ledger key (the row's first key, e.g.
#: "parcel:NC:madison:9716123456"): {"keys": {"tax_lien": [...]}}. For a short list a person is
#: waiting on (2026-12-24: NC rows held from WARM until the county says whether the 2025 bill is
#: unpaid). It only reorders rows this machine would select anyway: a key whose row is not due,
#: not owned here, held, or whose source is resting is not selected because of it, and a front
#: row that is another try at an unconfirmed answer stays inside the round's retry slots (it is
#: first among them). Delete the file when the list is done; a missing file means no front list.
FRONT_FILE = REPO / "var" / "verify_front_keys.json"
FRONT_BAND = -1


def load_front(path: Path | None = None) -> dict:
    """{signal: frozenset of keys}, or {} when there is no file. A file that cannot be read or
    has another shape raises ValueError: the caller refuses to sweep, as for the ownership file."""
    path = FRONT_FILE if path is None else path
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: not JSON ({exc})") from exc
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, dict) or not keys or not all(
            isinstance(sig, str) and isinstance(ks, list) and all(isinstance(k, str) and k for k in ks)
            for sig, ks in keys.items()):
        raise ValueError(f"{path}: must hold {{\"keys\": {{signal: [ledger key, ...]}}}}")
    return {sig: frozenset(ks) for sig, ks in keys.items()}


def unknown_owner_names(ownership: dict | None, known: set | frozenset) -> list[str]:
    """Names in an ownership list that are not registered verifiers. A misspelt name in a "not"
    list would silently leave this machine owning the source, and two machines would sweep it:
    the one failure the file exists to prevent. The sweep refuses to run on any."""
    if not ownership:
        return []
    return sorted(n for names in ownership.values() for n in names if n not in known)


def owned_here(name: str, ownership: dict | None) -> bool:
    if not ownership:
        return True
    if "only" in ownership:
        return name in ownership["only"]
    return name not in ownership["not"]


def order_band(tier: int, reason: str, verdict: str | None) -> int:
    """Which part of the queue a due row belongs to, best first (tier: core.tier_rank).

      0  HOT/WARM, never checked
      1  HOT/WARM, an answer that has aged out (or a verifier version bump)
      2  COLD, never checked
      3  HOT/WARM, another try at an unconfirmed answer        (RETRY_SLOTS per round)
      4  COLD, an aged-out answer other than stale
      5  COLD, another try, or re-reading a stale answer: a stale row is already withheld
         from scoring, so confirming it is still gone is the least useful request
    """
    retry = reason in ("retry", "retry_transient")
    if tier <= 1:
        return 0 if reason == "new" else 3 if retry else 1
    if reason == "new":
        return 2
    return 5 if retry or verdict == "stale" else 4


def select(board_path: Path, verifiers, ledgers: dict, *, county: str | None, cap: int,
           now: datetime, recheck_only: bool = False,
           tiers: set[str] | None = None,
           sources: set[str] | None = None,
           priority_first: bool = False,
           resting: frozenset | set | dict = frozenset(),
           held: dict | None = None,
           ownership: dict | None = None,
           front: dict | None = None,
           caps: dict | None = None,
           per_verifier: int = 0,
           resting_hosts: frozenset | set | dict = frozenset()) -> tuple[dict, dict]:
    """One streaming pass. Returns ({signal: [(prio, key, row, verifier)] best first},
    {signal: Counter of why rows were or were not due}). recheck_only: only rows that already
    have a ledger entry (TTL / VERSION re-checks), e.g. right after a VERSION bump. tiers:
    only rows of these tiers (HOT/WARM/COLD; "-" for untiered), e.g. to sample the COLD tail.
    sources: only rows whose `source` equals one of these (e.g. re-verify one scraper).
    caps: {signal: cap} overriding `cap` for those signals. per_verifier > 0: every verifier
    keeps its OWN best per_verifier rows instead of the signal sharing one top-`cap` list, so a
    signal of many county sites (tax_lien) gives each site a full round of work instead of the
    whole round going to whichever counties rank first. resting_hosts: rows whose verifier
    names (module rest_host(row)) a host resting on this machine are not selected."""
    # one queue per signal, or per (signal, verifier) under per_verifier
    heaps: dict[tuple, list] = {}
    retry_heaps: dict[tuple, list] = {}                                 # band 3 only

    # a verifier that cannot name a row's host (no module rest_host) and was refused by a host
    # resting here: its rows wait with that host (nearly all such verifiers ask one host)
    refused_verifiers = {n for e in (resting_hosts.values() if isinstance(resting_hosts, dict) else ())
                         for n in ((e or {}).get("verifiers") or [])}

    def cap_of(sig: str) -> int:
        return per_verifier if per_verifier > 0 else (caps or {}).get(sig, cap)

    def bucket(v) -> tuple:
        return (v.signal, v.name if per_verifier > 0 else "")

    def queues(sig: str) -> list:
        return [h for d in (heaps, retry_heaps) for (s, _), h in d.items() if s == sig]
    inheap: dict[str, dict] = {v.signal: {} for v in verifiers}   # key -> {address identity -> item}
    why: dict[str, Counter] = {v.signal: Counter() for v in verifiers}
    want_county = county.strip().lower() if county else None
    order = 0
    # a verifier that reads lazy-detail keys (DETAIL_KEYS, e.g. comps) gets them merged in from
    # the index-aligned sidecar; otherwise the slim stream, as before. A missing or mismatched
    # sidecar costs only those verifiers their rows, never the others' sweep.
    detail_keys = sorted({k for v in verifiers for k in (getattr(v, "detail_keys", ()) or ())})
    rows = iter_board_rows(board_path)
    if detail_keys:
        try:
            detail_source(Path(board_path).parent)
            rows = iter_board_rows_with_detail(board_path, detail_keys)
        except (FileNotFoundError, BoardIntegrityError) as exc:
            print(f"!! lazy-detail sidecar unavailable ({exc}); rows carry no {detail_keys}",
                  flush=True)
    for rec in rows:
        if want_county and str(rec.get("county") or "").strip().lower() != want_county:
            continue
        if tiers and (tier_of(rec) or "-") not in tiers:
            continue
        if sources and str(rec.get("source") or "") not in sources:
            continue
        done: set[str] = set()
        for v in verifiers:
            if v.signal in done or not v.safe_applies(rec):
                continue
            done.add(v.signal)             # first applicable verifier of a signal owns the row
            if not owned_here(v.name, ownership):          # another machine sweeps it
                why[v.signal]["not_owned_here"] += 1
                continue
            if held and held.get(str(rec.get("source") or "")) == v.signal:   # see HELD_SOURCES
                why[v.signal]["held_source"] += 1
                continue
            if v.name in resting:          # its source is refusing this machine: see REST_FILE
                why[v.signal]["resting_source"] += 1
                continue
            if resting_hosts:                                           # HOST_REST_FILE
                host_fn = getattr(v.module, "rest_host", None)
                if (host_fn(rec) in resting_hosts) if host_fn is not None \
                        else (v.name in refused_verifiers):
                    why[v.signal]["resting_host"] += 1
                    continue
            keys = v.ledger_keys(rec)      # property keys, or case id + property (IDENTITY)
            led = ledgers[v.signal]
            _, entry = led.find(keys, address=rec.get("street_address"))
            due, reason = L.is_due(entry, v, now)
            why[v.signal]["applies"] += 1
            if recheck_only and entry is None:
                why[v.signal]["skipped_new_recheck_only"] += 1
                continue
            why[v.signal][("due_" if due else "not_due_") + reason] += 1
            if not due:
                continue
            lt = parse_ts(((entry or {}).get("latest") or {}).get("checked_at"))
            order += 1
            # best first: HOT -> WARM -> COLD, the verifier's own priority (the tax verifiers:
            # the "2+ years and $500" flag first), never checked, oldest check, board order.
            # heapq is a min-heap: store the negated priority so h[0] is the WORST kept row.
            pri = v.priority_of(rec) if hasattr(v, "priority_of") else 0
            # priority_first: the verifier's own priority outranks the tier, so every flagged
            # row is checked before any unflagged row of a better tier.
            lead = (pri, tier_rank(rec)) if priority_first else (tier_rank(rec), pri)
            band = order_band(tier_rank(rec), reason, ((entry or {}).get("latest") or {}).get("verdict"))
            if front and keys[0] in front.get(v.signal, ()):   # FRONT_FILE: a row someone waits on
                why[v.signal]["front"] += 1
                if band == 3:
                    lead = (-1, -1)             # stays in the retry slots, first among them
                else:
                    band = FRONT_BAND
            prio = (band, *lead, 0 if lt is None else 1, lt.timestamp() if lt else 0.0, order, tier_rank(rec))
            item = (tuple(-x for x in prio), keys[0], rec, v.name)
            in_retry = band == 3
            h = (retry_heaps if in_retry else heaps).setdefault(bucket(v), [])
            seen = inheap[v.signal]
            room = min(RETRY_SLOTS, cap_of(v.signal) // 10) if in_retry else cap_of(v.signal)
            why[v.signal][f"band_{band}"] += 1
            slots = seen.setdefault(keys[0], {})        # address identity -> queued item
            ident = _ident(led, rec)
            prev = slots.get(ident)
            if prev is None and led.address_scoped and slots:
                if ident == "":
                    # a row with no house-numbered address rides on a queued row of its property
                    why[v.signal]["same_property_queued"] += 1
                    continue
                if "" in slots:                          # the numbered row replaces the rider
                    old = slots.pop("")
                    oh = _heap_holding(old, *queues(v.signal))
                    oh.remove(old)
                    heapq.heapify(oh)
            if prev is not None:
                # another board row of the same property (of the same case, for a case-scoped
                # verifier) is already queued: one check covers both (they share the ledger
                # entry); keep the better-ranked row. In an address-scoped ledger (tax_lien) rows
                # of one parcel with DIFFERENT house-numbered addresses are different checks (a
                # verdict is about the address it was verified for: ledger.ADDRESS_SCOPED_SIGNALS)
                why[v.signal]["same_property_queued"] += 1
                if item[0] > prev[0]:
                    ph = _heap_holding(prev, *queues(v.signal))
                    if ph is h:
                        h[h.index(prev)] = item
                        heapq.heapify(h)
                        slots[ident] = item
                    elif len(h) < room or (h and item[0] > h[0][0]):
                        ph.remove(prev)                  # the better row lives in the other part
                        heapq.heapify(ph)
                        if len(h) < room:
                            heapq.heappush(h, item)
                        else:
                            gone = heapq.heapreplace(h, item)
                            seen.get(gone[1], {}).pop(_ident(led, gone[2]), None)
                        slots[ident] = item
                continue
            if room <= 0:
                continue
            if len(h) < room:
                heapq.heappush(h, item)
                slots[ident] = item
            elif h and item[0] > h[0][0]:
                gone = heapq.heapreplace(h, item)
                seen.get(gone[1], {}).pop(_ident(led, gone[2]), None)
                slots[ident] = item
    out = {v.signal: [] for v in verifiers}
    byname = {v.name: v for v in verifiers}
    for b in sorted(set(heaps) | set(retry_heaps)):
        c = cap_of(b[0])
        # the retry slots are kept against the COLD parts of the queue only: a HOT/WARM row
        # that was never checked or whose answer aged out (bands 0 and 1) is never displaced
        main = sorted(heaps.get(b, []), key=lambda i: i[0], reverse=True)[:c]
        ahead = sum(1 for i in main if -i[0][0] <= 1)
        kept = sorted(retry_heaps.get(b, []), key=lambda i: i[0], reverse=True)[:max(0, c - ahead)]
        out[b[0]] += main[:max(0, c - len(kept))] + kept
    for sig, items in out.items():
        items.sort(key=lambda i: i[0], reverse=True)                     # best first
        out[sig] = [(tuple(-x for x in i[0]), i[1], i[2], byname[i[3]]) for i in items]
    return out, why


def _heap_holding(item, *hs):
    for h in hs:
        if any(x is item for x in h):
            return h
    raise ValueError("queued item is in neither part of the queue")


async def _verify(v, row, fetcher, row_timeout_s: float):
    try:
        res = await asyncio.wait_for(v.verify(row, fetcher), timeout=row_timeout_s)
    except Exception as exc:  # noqa: BLE001 - a verifier crash is an unconfirmed answer
        res = result(v.signal, "unconfirmed",
                     {"reason": "verifier_error",
                      "error": f"{type(exc).__name__}: {str(exc)[:200]}"},
                     source=v.source, version=v.version, verifier=v.name)
    if not res.verifier:
        res.verifier = v.name
    if not res.verifier_version:
        res.verifier_version = v.version
    return res


async def _verify_noting_rests(v, row, fetcher, row_timeout_s: float):
    """(_verify's answer, the resting hosts the fetcher refused during this check)."""
    hits: list = []
    token = REST_HITS.set(hits)
    try:
        res = await _verify(v, row, fetcher, row_timeout_s)
    finally:
        REST_HITS.reset(token)
    return res, hits


async def _prefetch(v, rows: list, fetcher, timeout_s: float) -> None:
    """Let a verifier that can ask for many rows in one request do so (module prefetch(rows,
    client)); verify() then reads its cache and asks one by one for whatever is not in it. A
    failure here costs nothing but the saving."""
    fn = getattr(v.module, "prefetch", None)
    if not callable(fn):
        return
    try:
        await asyncio.wait_for(fn(rows, fetcher), timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001
        print(f"  {v.signal}: {v.name} prefetch failed ({type(exc).__name__}: {str(exc)[:120]}); "
              f"rows are asked one by one", flush=True)


def _transient(v, res) -> bool:
    fn = getattr(v, "is_transient", None)
    return bool(callable(fn) and fn(res.to_dict()))


async def run_checks(plan: dict, ledgers: dict, fetcher, *, budget_s: float, save_every: int,
                     row_timeout_s: float, host: str, defer_wait_s: float = 120.0,
                     rest_file: Path | None = None, concurrent: bool = True) -> dict:
    """Check every planned row, best first, and merge each answer into its ledger.

    DEFERRAL (2026-10-08). An answer about the SOURCE's health (the verifier's TRANSIENT_REASONS,
    e.g. qPayBill tenant_unhealthy while its circuit is open, or a verifier_error) is not
    recorded at once: the row goes to the back of the run and is checked once more after the main
    pass, after a pause of up to `defer_wait_s` (inside the time budget) so a short outage can
    end. Its second answer is recorded, whatever it is; a row the budget never reaches again gets
    its first answer. Before this, one minute of vendor 503s answered about 1,000 qPayBill rows
    tenant_unhealthy in 20 seconds and ended the run.

    SIGNALS RUN SIDE BY SIDE (2026-12-24). They used to run one after another, so one slow
    signal held up every later one and a larger cap for one starved the rest. Each signal has its
    own ledger and saves only its own; the fetcher still spaces every host, whichever signal asks
    (two signals that share a host share its one slot). The time budget is the run's, not a
    signal's. concurrent=False restores the old order.

    A HOST RESTING on this machine (fetch.py HOST RESTS) answers nothing: a row whose check was
    refused for that reason is left unrecorded (it is due again next run and is not selected
    while the host rests) and never counts toward resting its verifier."""
    t0 = time.monotonic()
    tallies: dict[str, Counter] = {sig: Counter() for sig in plan}
    tripped: dict[str, str] = {}      # verifier name -> the source-health reason that rested it
    answered: set[str] = set()        # verifiers that gave any answer about a row
    refused_by_host: dict[str, set] = {}   # resting host -> verifiers whose checks it refused

    async def one_signal(sig: str, items: list) -> None:
        led = ledgers[sig]
        tally = tallies[sig]
        since_save = 0
        last_save = [time.monotonic()]

        def record(prio, key, row, v, res, note: str = "") -> None:
            nonlocal since_save
            entry = led.record(row, res, ttl_days=v.ttl_days, governs=v.governs_of(res.to_dict()),
                               keys=v.ledger_keys(row))
            # owner_name is redacted by DEFAULT (the ledger is pushed to a PUBLIC repo), not only
            # when a verifier module remembers to opt in via ROW_SUMMARY_EXCLUDE -- found
            # 2026-10-13: avalon_tax.py and divorce_sc_wall.py both forgot it, leaking 547 and 198
            # real owner names respectively (every other verifier's own ROW_SUMMARY_EXCLUDE =
            # ("owner_name",) line happened to cover the same default, which is why this went
            # unnoticed -- 28 of 32 verifiers independently reaching the same exclusion is itself
            # the sign the default belongs here, not in each new module). A verifier adds MORE
            # fields to drop via its own ROW_SUMMARY_EXCLUDE; none needs owner_name published.
            for f in {"owner_name"} | set(getattr(v.module, "ROW_SUMMARY_EXCLUDE", ()) or ()):
                (entry.get("row") or {}).pop(f, None)     # e.g. jail_booking: no owner_name
            tally[res.verdict] += 1
            tally["checked"] += 1
            print(f"  {sig} {res.verdict:11} {key}  {row.get('street_address') or ''} "
                  f"[{('HOT', 'WARM', 'COLD', '-')[int(prio[-1])]}] {note}"
                  f"{_brief(res.evidence)}", flush=True)
            since_save += 1
            if since_save >= save_every and time.monotonic() - last_save[0] >= SAVE_MIN_SECONDS:
                _save_noting_stall(led, host, fetcher)
                since_save = 0
                last_save[0] = time.monotonic()

        deferred: list = []

        async def work(part: list) -> None:
            streak = 0
            v0 = part[0][3]
            batch = int(getattr(v0.module, "PREFETCH_BATCH", 0) or 0)
            for n, (prio, key, row, v) in enumerate(part):
                if time.monotonic() - t0 > budget_s:
                    tally["budget_stop"] += 1
                    break
                if batch > 0 and n % batch == 0:
                    await _prefetch(v, [it[2] for it in part[n:n + batch]], fetcher,
                                    max(row_timeout_s, 180.0))
                res, host_resting = await _verify_noting_rests(v, row, fetcher, row_timeout_s)
                if host_resting:
                    # no request was sent, so whatever the verifier made of the refusal is not
                    # an answer about the row (most report a plain "unconfirmed"): never recorded
                    tally["left_for_a_resting_host"] += 1
                    for h in host_resting:
                        refused_by_host.setdefault(h, set()).add(v.name)
                    continue
                if _transient(v, res):
                    deferred.append((prio, key, row, v, res))
                    tally["deferred"] += 1
                    streak += 1
                    if rest_file is not None and streak >= REST_BREAK_AFTER:
                        tripped[v.name] = str((res.evidence or {}).get("reason") or "")
                        tally["left_for_a_resting_source"] += len(part) - n - 1
                        print(f"  {sig}: {v.name} gave {streak} source-health answers in a row "
                              f"({tripped[v.name]}); it rests, {len(part) - n - 1} of its rows "
                              f"left unfetched", flush=True)
                        break
                    continue
                streak = 0
                answered.add(v.name)
                record(prio, key, row, v, res)

        # One worker per verifier (= per county-site vendor), each walking its rows best-first.
        # The fetcher spaces requests per host and the qPayBill tenants share one slot, so the
        # workers never hit one host faster than the single-file sweep did; different vendors
        # overlap instead of waiting behind each other (a 29-hour sweep became a few hours).
        parts: dict[str, list] = {}
        for it in items:
            parts.setdefault(it[3].name, []).append(it)
        await asyncio.gather(*(work(p) for p in parts.values()))
        for prio, key, row, v, first in [d for d in deferred if d[3].name in tripped]:
            record(prio, key, row, v, first, note="(not re-checked: source resting) ")
        deferred = [d for d in deferred if d[3].name not in tripped]
        if deferred:
            left = budget_s - (time.monotonic() - t0)
            pause = max(0.0, min(defer_wait_s, left - 1.0))
            print(f"  {sig}: {len(deferred)} answer(s) about source health deferred; "
                  f"re-checking after {pause:.0f}s", flush=True)
            if pause > 0:
                await asyncio.sleep(pause)
            for prio, key, row, v, first in deferred:
                if time.monotonic() - t0 > budget_s:
                    record(prio, key, row, v, first, note="(not re-checked: budget) ")
                    continue
                tally["rechecked_after_deferral"] += 1
                again, host_resting = await _verify_noting_rests(v, row, fetcher, row_timeout_s)
                if host_resting:
                    tally["left_for_a_resting_host"] += 1      # its host went to rest meanwhile
                    for h in host_resting:
                        refused_by_host.setdefault(h, set()).add(v.name)
                    continue
                if not _transient(v, again):
                    answered.add(v.name)
                record(prio, key, row, v, again, note="(re-check) ")
        _save_noting_stall(led, host, fetcher)

    if concurrent:
        done = await asyncio.gather(*(one_signal(s, i) for s, i in plan.items()),
                                    return_exceptions=True)
        unreadable = [e for e in done if isinstance(e, L.LedgerUnreadable)]
        for sig, exc in zip(plan, done):
            if isinstance(exc, BaseException):       # one signal's crash must not lose the others
                tallies[sig]["signal_error"] += 1
                print(f"!! {sig}: stopped on {type(exc).__name__}: {str(exc)[:200]}", flush=True)
    else:
        for sig, items in plan.items():
            await one_signal(sig, items)
    if rest_file is not None:
        for name, e in note_round(rest_file, tripped, answered).items():
            print(f"resting {name} for {e['hours']}h (rest {e['trips']} in a row, {e['reason']}); "
                  f"until {e['until']}", flush=True)
    if refused_by_host and hasattr(fetcher, "note_refused"):
        fetcher.note_refused(refused_by_host)
    run_checks.last_tripped = dict(tripped)
    if concurrent and unreadable:
        raise unreadable[0]
    return {s: dict(c) for s, c in tallies.items()}


def _brief(ev: dict) -> str:
    bits = []
    for k in ("total_delinquent", "years_delinquent", "reason", "owner_match",
              "value_ratio_board_to_county", "comps_matched", "comps_mismatched",
              "comps_not_found"):
        if ev.get(k) not in (None, "", 0, {}):
            bits.append(f"{k}={ev[k]}")
    for c in ev.get("bills_checked") or []:
        if c.get("paid_late"):
            bits.append(f"paid_late {c.get('year')} on {c.get('paid_on')}")
    return " ".join(bits)


#: A mid-run save re-reads and rewrites the whole ledger on the event loop (tax_lien: 220 MB,
#: several seconds), and every request in flight stands still meanwhile. Every --save-every rows
#: was fine at 500 rows a round; at 2,000+ it pinned the loop at 100% CPU and timed out healthy
#: hosts' connections (VM1, 2026-12-25). So also no more often than this; a crash loses at most
#: this many seconds of checks, which are simply due again.
SAVE_MIN_SECONDS = float(os.environ.get("VERIFY_SAVE_MIN_SECONDS", "180"))


def _save_noting_stall(led, host: str, fetcher) -> None:
    _save(led, host)
    note = getattr(fetcher, "note_stall", None)
    if note is not None:
        note()      # requests that were in flight across the save do not count against a host


def _save(led, host: str) -> None:
    """Merge with the copy on disk, either layout (another writer, e.g. the human lane), then
    write. led.path is the shard directory or the single file; its parent is the ledger dir."""
    try:
        disk = L.Ledger.load(led.signal, led.path.parent if led.path else None)
        led.merge_from(disk)
    except L.LedgerUnreadable:
        raise
    led.save(host=host)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--signal", action="append", default=None,
                    help="signal(s) to sweep (repeatable or comma-separated); default: all")
    ap.add_argument("--county", default=None, help="only rows in this county")
    ap.add_argument("--max-rows", type=int,
                    default=int(os.environ.get("VERIFY_MAX_ROWS_PER_SIGNAL", "2000")),
                    help="per-signal cap on rows checked this run (default 2000)")
    ap.add_argument("--budget-s", type=float,
                    default=float(os.environ.get("VERIFY_MAX_SECONDS", "5400")),
                    help="global time budget for the live checks (default 5400 s)")
    ap.add_argument("--row-timeout-s", type=float, default=120.0)
    ap.add_argument("--defer-wait-s", type=float,
                    default=float(os.environ.get("VERIFY_DEFER_WAIT_S", "120")),
                    help="pause before re-checking rows whose answer was about source health "
                         "(default 120 s, inside --budget-s)")
    ap.add_argument("--save-every", type=int, default=10)
    ap.add_argument("--capture-dir", default=None,
                    help="save every fetched response body here (fixtures, audits)")
    ap.add_argument("--ledger-dir", default=None, help="default docs/handoff/verification")
    ap.add_argument("--docs", default=str(REPO / "docs"), help="board directory (read-only)")
    ap.add_argument("--source", action="append", default=None,
                    help="only rows of this board source slug (repeatable or comma-separated)")
    ap.add_argument("--tier", action="append", default=None,
                    help="only rows of this tier (HOT/WARM/COLD, repeatable or comma-separated)")
    ap.add_argument("--recheck-only", action="store_true",
                    help="only rows already in the ledger (TTL/VERSION re-checks), no new rows")
    ap.add_argument("--priority-first", action="store_true",
                    help="order by the verifier's own priority (tax: the '2+ years and $500' "
                         "flag) before the HOT/WARM/COLD tier")
    ap.add_argument("--dry-run", action="store_true", help="select candidates only")
    ap.add_argument("--verifier", action="append", default=None,
                    help="this run takes rows of these verifiers only (by name, repeatable); "
                         "a verifier this machine does not own (var/verify_ownership.json) is refused")
    ap.add_argument("--auto-cap", default=None, metavar="START:MAX",
                    help="per-signal row caps kept in var/verify_caps.json instead of one "
                         "--max-rows: each signal starts at START and doubles (to MAX) only "
                         "after a round it filled with no refusal; a refusal halves it")
    ap.add_argument("--per-verifier-rows", type=int, default=0,
                    help="each verifier keeps its own best N rows (instead of the signal "
                         "sharing one top --max-rows list), so every county site works all round")
    ap.add_argument("--one-signal-at-a-time", action="store_true",
                    help="run the signals one after another, as before 2026-12-24")
    ap.add_argument("--no-rest", action="store_true",
                    help="ignore var/verify_resting.json: select rows of resting verifiers too, "
                         "and rest none this run (e.g. to try a source again by hand)")
    args = ap.parse_args(argv)

    RUN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    fh = open(RUN_LOCK, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another verification sweep holds logs/.verification_sweep.lock, skipping", flush=True)
        return 0
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        return run(args)
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def run(args) -> int:
    now = utc_now()
    host = socket.gethostname()
    wanted = None
    if args.signal:
        wanted = {s.strip() for arg in args.signal for s in arg.split(",") if s.strip()}
    verifiers = [v for v in discover() if wanted is None or v.signal in wanted]
    if not verifiers:
        print(f"no verifier for {sorted(wanted or [])}", flush=True)
        return 2
    ldir = Path(args.ledger_dir) if args.ledger_dir else L.ledger_dir()
    ledgers = {}
    for v in verifiers:
        if v.signal in ledgers:
            continue
        try:
            ledgers[v.signal] = L.Ledger.load(v.signal, ldir)
        except L.LedgerUnreadable as exc:
            print(f"!! ledger unreadable, refusing to overwrite it: {exc}", flush=True)
            return 1
    print(f"verifiers: {', '.join(f'{v.name}({v.signal} {v.version}, ttl {v.ttl_days:g}d)' for v in verifiers)}"
          f" | ledgers: {', '.join(f'{s}={len(led.rows)}' for s, led in ledgers.items())}", flush=True)

    resting = {} if args.no_rest else load_resting(REST_FILE, now)
    host_rest_file = None if args.no_rest else HOST_REST_FILE
    resting_hosts = load_resting_hosts(host_rest_file, now)
    if resting_hosts:
        print("resting hosts (not answering this machine, their rows not selected): "
              + ", ".join(f"{h} until {e.get('until')}" for h, e in sorted(resting_hosts.items())),
              flush=True)
    caps, cap_range = None, None
    if args.auto_cap:
        try:
            lo, hi = (int(x) for x in args.auto_cap.split(":"))
            assert 0 < lo <= hi
        except (ValueError, AssertionError):
            print(f"!! --auto-cap wants START:MAX, got {args.auto_cap!r}", flush=True)
            return 2
        cap_range = (lo, hi)
        caps = load_caps(CAPS_FILE, sorted({v.signal for v in verifiers}), lo, hi)
        print(f"row caps this run ({CAPS_FILE.name}): {caps}", flush=True)
    if resting:
        print("resting (source refusing this machine, rows not selected): "
              + ", ".join(f"{n} until {e.get('until')}" for n, e in sorted(resting.items())), flush=True)
    held = {} if (args.source or args.no_rest) else held_sources(now)
    try:
        ownership = load_ownership()
    except (ValueError, OSError) as exc:
        print(f"!! ownership file unreadable, refusing to sweep: {exc}", flush=True)
        return 1
    if args.verifier:
        names = frozenset(n.strip() for a in args.verifier for n in a.split(",") if n.strip())
        foreign = sorted(n for n in names if not owned_here(n, ownership))
        if foreign:
            print(f"!! --verifier names verifiers this machine does not own: {foreign}", flush=True)
            return 1
        ownership = {"only": names}
    bad = unknown_owner_names(ownership, {v.name for v in discover()})
    if bad:
        print(f"!! ownership names that are not registered verifiers, refusing to sweep: {bad}", flush=True)
        return 1
    if ownership:
        k = "only" if "only" in ownership else "not"
        print(f"ownership on this machine: {k} {sorted(ownership[k])} (other rows: not_owned_here)", flush=True)
    try:
        front = load_front()
    except (ValueError, OSError) as exc:
        print(f"!! front list unreadable, refusing to sweep: {exc}", flush=True)
        return 1
    if front:
        print(f"front list ({FRONT_FILE.name}): {({s: len(k) for s, k in sorted(front.items())})} keys; "
              f"due rows among them go first (count: 'front' below)", flush=True)
    t0 = time.monotonic()
    plan, why = select(Path(args.docs) / "listings.json.gz", verifiers, ledgers,
                       county=args.county, cap=max(0, args.max_rows), now=now,
                       recheck_only=args.recheck_only,
                       tiers={t.strip().upper() for a in (args.tier or []) for t in a.split(",") if t.strip()} or None,
                       sources={t.strip() for a in (args.source or []) for t in a.split(",") if t.strip()} or None,
                       priority_first=args.priority_first, resting=resting,
                       held=held, ownership=ownership, front=front, caps=caps,
                       per_verifier=max(0, args.per_verifier_rows),
                       resting_hosts=resting_hosts)
    scan_s = time.monotonic() - t0
    for sig in plan:
        tiers = Counter(("HOT", "WARM", "COLD", "-")[int(p[0][-1])] for p in plan[sig])
        print(f"{sig}: {dict(why[sig])} | this run {len(plan[sig])} rows {dict(tiers)} "
              f"(board scan {scan_s:.0f}s)", flush=True)
    if args.dry_run:
        for sig, items in plan.items():
            for prio, key, row, v in items[:15]:
                print(f"  candidate {sig} {key} {row.get('street_address') or ''} via {v.name}",
                      flush=True)
        print("dry run: nothing fetched, nothing written", flush=True)
        return 0

    fetcher = Fetcher(capture_dir=args.capture_dir, host_rest_file=host_rest_file)
    t1 = time.monotonic()
    tallies = asyncio.run(run_checks(plan, ledgers, fetcher, budget_s=args.budget_s,
                                     save_every=max(1, args.save_every),
                                     row_timeout_s=args.row_timeout_s, host=host,
                                     defer_wait_s=max(0.0, args.defer_wait_s),
                                     rest_file=None if args.no_rest else REST_FILE,
                                     concurrent=not args.one_signal_at_a_time))
    secs = round(time.monotonic() - t1)
    if caps is not None:
        byname = {v.name: v.signal for v in verifiers}
        refused = {byname[n] for n in getattr(run_checks, "last_tripped", {}) if n in byname}
        new = next_caps(caps, {s: len(i) for s, i in plan.items()}, tallies, refused, *cap_range)
        moved = {s: f"{caps[s]}->{new[s]}" for s in caps if new[s] != caps[s]}
        save_caps(CAPS_FILE, new)
        print(f"row caps for the next run: {moved or 'unchanged'}", flush=True)
    paths = []
    for sig, led in ledgers.items():
        led.last_run = {"at": iso_z(datetime.now(timezone.utc)), "host": host,
                        "county": args.county, "seconds": secs,
                        "max_rows": (caps or {}).get(sig, args.max_rows),
                        "per_verifier_rows": args.per_verifier_rows or None,
                        "recheck_only": bool(args.recheck_only), "tier": args.tier,
                        "source": args.source,
                        "selection": dict(why.get(sig) or {}), "result": tallies.get(sig, {}),
                        "requests": fetcher.stats()}
        _save(led, host)
        paths.append(led.path)
        c = led.counts()
        print(f"{sig}: this run {tallies.get(sig, {})} in {secs}s | ledger {c} -> "
              f"{led.path}", flush=True)
    print(f"requests: {fetcher.stats()}", flush=True)

    checked = sum(t.get("checked", 0) for t in tallies.values())
    msg = ("verification hand-off: " + "; ".join(
        f"{sig} +{t.get('checked', 0)} ({', '.join(f'{k} {n}' for k, n in sorted(t.items()) if k not in ('checked', 'budget_stop', 'deferred', 'rechecked_after_deferral'))})"
        for sig, t in tallies.items()) + f" [{now.date().isoformat()}]")
    if not checked:
        print("nothing checked; no commit", flush=True)
    else:
        res, detail = L.publish_ledgers(paths, msg)
        print(f"git: {res} {detail}", flush=True)
    export_punchlist(Path(args.docs) / "listings.json.gz", ldir)
    return 0


def export_punchlist(board: Path, ldir: Path) -> int:
    """The sweep's last step (docs/VERIFICATION_HANDOFF_PLAN.md section h): re-export the wall
    punch list from the ledgers just saved and write data/handoff/wall_punchlist.ready for the
    walled-source platform's watcher. A separate process (its own board pass, its memory freed
    when it exits), after this run's board scan is over. VERIFY_PUNCHLIST_EXPORT=0 skips it;
    a failure is printed and never fails the sweep. Returns the export's exit code."""
    if os.environ.get("VERIFY_PUNCHLIST_EXPORT") == "0":
        print("punch list export: skipped (VERIFY_PUNCHLIST_EXPORT=0)", flush=True)
        return 0
    # ONCE A DAY (2026-12-24): each export is its own board pass (2.4-2.7 GB peak) and the sweep
    # now runs about 30 rounds a day. VERIFY_PUNCHLIST_MIN_HOURS=0 exports every run, as before.
    real = Path(ldir).resolve() == L.LEDGER_DIR.resolve()
    min_h = float(os.environ.get("VERIFY_PUNCHLIST_MIN_HOURS", "20"))
    if real and min_h > 0:
        try:
            age_h = (time.time() - PUNCHLIST_STAMP.stat().st_mtime) / 3600
        except OSError:
            age_h = None
        if age_h is not None and age_h < min_h:
            print(f"punch list export: skipped (last one {age_h:.1f}h ago, one per {min_h:g}h)",
                  flush=True)
            return 0
    import subprocess
    cmd = [sys.executable, str(REPO / "scripts" / "export_wall_punchlist.py"),
           "--board", str(board), "--ledger-dir", str(ldir), "--ready-marker",
           # owner decision 2026-10-12: LiensNC is construction lien-agent filings, not a distress
           # signal, so it is never a punch-list candidate.
           "--exclude-source", "counties_generic.liensnc", "--exclude-source", "liensnc"]
    if Path(ldir).resolve() != L.LEDGER_DIR.resolve():
        # a sweep on another ledger directory (a test, a dry copy) never overwrites the real
        # punch list, marker or committed summary: its export goes beside that directory
        side = Path(ldir).parent / "wall_punchlist_out"
        cmd += ["--out-dir", str(side), "--summary", str(side / "wall_punchlist_summary.json")]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=float(os.environ.get("VERIFY_PUNCHLIST_TIMEOUT_S", "1800")))
    except Exception as exc:  # noqa: BLE001 - the sweep's ledgers are already saved
        print(f"!! punch list export failed: {type(exc).__name__}: {exc}", flush=True)
        return 1
    tail = (r.stdout or "").strip().splitlines()
    print("punch list export: rc=%d %s" % (r.returncode, " | ".join(
        ln for ln in tail if ln.startswith(("{", "ready marker", "peak_rss")))), flush=True)
    if r.returncode:
        print((r.stderr or "")[-1500:], flush=True)
    elif real:
        try:
            PUNCHLIST_STAMP.parent.mkdir(parents=True, exist_ok=True)
            PUNCHLIST_STAMP.touch()
        except OSError:
            pass
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
