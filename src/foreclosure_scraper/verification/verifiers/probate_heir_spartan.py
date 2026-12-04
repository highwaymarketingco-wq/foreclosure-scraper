"""probate_heir, SC counties on the Spartan "Public Probate Inquiry" app (Greenwood, Newberry,
Calhoun): is the decedent-party match a board row's raw['probate'] carries still on the court's
own decedent index, re-checked against the SAME live source the claim came from.

THE CLAIM. enrichment_probate_spartan.py is a MATCHING enrichment over rows the board already
has (from ANY original producer -- tax, ROD, whatever first scraped the row): it stamps
raw['probate'] (decedent, case_number, case_year, court, party_type, source) onto a row whose
owner name fits a decedent in the county's Spartan index. This is read by gap_matrix.py's
atty_probate_case Spec (checks raw['probate'], ledger="probate_heir|heir_roll") and by
fullmer_rank.py's "probate_heirs" scoring bucket (has_real_probate(raw['probate'])) -- but
nothing ever re-checks whether the match still holds after it was made.

THE SOURCE. The SAME shared cache/pagination/parsing enrichment_probate_spartan.py already
maintains (PORTALS/load_cache/save_cache/read_index) -- no new network code, no new vendor
parsing. Unlike Greenville's AS/400 portal (which exposes a per-case-number detail page with an
explicit Closed Date), Spartan's CasePartySearch grid returns no per-case status field at all --
the only way to tell "still on record" from "resolved/removed" is whether the case number still
appears in a fresh pull of the county's whole decedent index.

LIVE-CONFIRMED CASES GENUINELY GET REMOVED, NOT JUST ADDED (2026-12-04, not assumed): forced an
independent fresh re-fetch of Newberry's full index (13,316 rows) and diffed it by case number
against the on-disk 2026-11-24 cache (13,298 rows) -- 1 case removed, 19 added in the ~10-day
gap. So "not in a fresh pull" is a real, meaningful signal, not permanent noise on an
append-only index.

BULK, not per-row: the whole county index is fetched/refreshed at most once per sweep run
(shared across every Greenwood/Newberry/Calhoun row that run checks), reusing the exact same
on-disk cache file (data/probate_index/<county>.json, 30-day TTL) the producers
(greenwood_probate.py / newberry_probate.py) and the enrichment pass already maintain -- one
coherent cache across every caller, never two independently-drifting copies. Same per-run
weakref-cached-task shape as tax_lien_craven.py's own bulk delinquent-pool fetch, generalized
to one Task per (client, county) pair since this verifier covers 3 counties, not 1.

VERDICTS, and why there is no `refuted` branch (same reasoning as every sibling tax_lien
verifier in this file family): `applies()` matches ONLY rows carrying
enrichment_probate_spartan.py's own stamp (raw['probate']['source'] == SOURCE) with a real
case_number -- so by construction every row this verifier ever checks was ALREADY a real
decedent-index hit at some past checked_at, via this EXACT same live source, never inferred.
  confirmed    the case number is still in a fresh pull of the county's decedent index.
  stale        the case number is NOT in a fresh pull -- the match was real when made (the same
               live source already proved it) and the case has since been removed (settled/
               purged), the "resolved, not live any more" verdict same as every stale
               probate_heir sibling verifier.
  unconfirmed  no usable case_number/county, or the index fetch failed/errored.
  refuted      never (see above).

GOVERNS: "probate_heirs" -- fullmer_rank.py's own scoring-bucket name for this exact signal
(has_real_probate(raw['probate'])). Confirmed fullmer_rank.py does NOT currently read
verification_sweep's suppression set anywhere (no suppressed_scorer_signals() call near this
bucket) -- so this is safe, additive metadata today (closes the gap_matrix ledger check; a
future scorer change could wire real suppression off this exact GOVERNS name without touching
this file again), not a live behavior change to scoring.

IDENTITY: "case" (case_identity) -- the claim is about the COURT CASE/decedent match, not
whatever property the row happens to be on (most of these rows' original producer has nothing
to do with probate at all).

PRIVACY (public ledger): evidence holds the case number, county, and index size only; never the
decedent's name. ROW_SUMMARY_EXCLUDE drops owner_name.
"""
from __future__ import annotations

import asyncio
import time
import weakref
from typing import Any, Optional

from ...enrichment_probate_spartan import PORTALS, SOURCE as SPARTAN_SOURCE, load_cache, read_index, save_cache
from ...http_client import client as http_client_factory
from ..core import VerificationResult, case_id, result

SIGNAL = "probate_heir"
VERSION = "v1"
TTL_DAYS = 30           # a case's status changes on the court's own schedule, not daily
RETRY_DAYS = 7
SOURCE = SPARTAN_SOURCE
GOVERNS: tuple[str, ...] = ("probate_heirs",)
IDENTITY = "case"
ROW_SUMMARY_EXCLUDE = ("owner_name",)
TRANSIENT_REASONS = ("fetch_failed", "layer_unavailable")

COUNTIES: tuple[str, ...] = tuple(PORTALS.keys())
_FETCH_BUDGET_S = 500.0
_NAME = __name__.rsplit(".", 1)[-1]


def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def _raw(row: Any) -> dict:
    r = _get(row, "raw")
    return r if isinstance(r, dict) else {}


def _probate_block(row: Any) -> dict:
    b = _raw(row).get("probate")
    return b if isinstance(b, dict) else {}


def applies(row: Any) -> bool:
    county = str(_get(row, "county") or "").strip()
    state = str(_get(row, "state") or "").strip().upper()
    if state != "SC" or county not in COUNTIES:
        return False
    b = _probate_block(row)
    return b.get("source") == SOURCE and bool(str(b.get("case_number") or "").strip())


def case_identity(row: Any) -> Optional[str]:
    b = _probate_block(row)
    return case_id("spartanprob", _get(row, "county"), b.get("case_number"))


def priority(row: Any) -> int:
    return 0


class _Index:
    __slots__ = ("cases", "error")

    def __init__(self) -> None:
        self.cases: set[str] = set()
        self.error: Optional[str] = None


async def _fetch_county_index(county: str) -> _Index:
    idx = _Index()
    try:
        cache = load_cache(county)
        deadline = time.monotonic() + _FETCH_BUDGET_S
        async with http_client_factory(timeout=60.0) as http:
            doc = await read_index(http, PORTALS[county], cache, deadline)
        save_cache(county, doc)
        idx.cases = {c for c, _name in doc.get("rows") or ()}
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        idx.error = f"{type(exc).__name__}: {str(exc)[:160]}"
    return idx


#: client -> {county: _Index | asyncio.Task}: one index load per (sweep-run client, county)
#: pair, shared by every row of that county this run checks -- same shape as
#: tax_lien_craven._RUNS, generalized to multiple counties.
_RUNS: "weakref.WeakKeyDictionary[Any, dict[str, Any]]" = weakref.WeakKeyDictionary()


async def _index_for(client: Any, county: str) -> _Index:
    try:
        per = _RUNS.get(client)
    except TypeError:
        per = None
    if per is None:
        per = {}
        try:
            _RUNS[client] = per
        except TypeError:
            pass
    cur = per.get(county)
    if isinstance(cur, _Index):
        return cur
    loop = asyncio.get_running_loop()
    if not (isinstance(cur, asyncio.Task) and cur.get_loop() is loop):
        cur = loop.create_task(_fetch_county_index(county))
        per[county] = cur

        def _done(t: "asyncio.Task", county=county, per=per) -> None:
            if not t.cancelled() and t.exception() is None:
                per[county] = t.result()
        cur.add_done_callback(_done)
    return await asyncio.shield(cur)


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any) -> VerificationResult:
    county = str(_get(row, "county") or "").strip()
    b = _probate_block(row)
    case_number = str(b.get("case_number") or "").strip()
    if not case_number or county not in COUNTIES:
        return _res("unconfirmed", {"reason": "missing_case_or_county", "county": county})
    idx = await _index_for(client, county)
    ev: dict[str, Any] = {"county": county, "case_number": case_number}
    if idx.error:
        ev.update(reason="layer_unavailable", error=idx.error)
        return _res("unconfirmed", ev)
    ev["index_size"] = len(idx.cases)
    if case_number in idx.cases:
        return _res("confirmed", ev)
    ev["reason"] = "not_in_current_index"
    return _res("stale", ev)
