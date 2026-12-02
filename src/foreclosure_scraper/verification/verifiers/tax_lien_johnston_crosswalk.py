"""tax_lien, Johnston County NC: is the legacy parcel this row's crosswalk already matched STILL
on the county's own live delinquent-tax roll today?

WHY THIS EXISTS (2026-12-02 gap_matrix atty_tax_verified_confirmed investigation, NC/Johnston,
1,897 applicable rows, 0 confirmed). scrapers/counties_nc/johnston_delinquent_tax_crosswalk.py
already crosswalks Johnston County NC's own public delinquent-tax export
(www.johnstonnc.gov/tax2/tcontent.cfm?pid=files) to the board's modern 12-digit PIN via NC OneMap
owner/address matching, and enrichment_johnston_two_year_delinquent.py already restates that into
raw['two_year_delinquent'] / raw['multi_year_delinquent_tax'] -- but nothing turned either into
this county's own atty_tax_verified_confirmed signal (ledger="tax_lien").

tax_lien_johnston.py (the live my.johnstonnc.gov PayIt Gov portal verifier) already exists and is
correctly auto-discovered, but is STARVED -- documented in that module, 2026-11-21 investigation:
only 8 of Johnston's ~3,554 board rows carry a parcel_id already in the PayIt portal's own
account-number shape ("01E08015R"); the other ~3,546 hold the 12-digit GIS PIN the crosswalk
itself produces ("169310463592"), and no free crosswalk from that PIN to the portal's own account
number was found (parcel_cache and NC OneMap both expose a THIRD, different identifier).

This verifier does not need that crosswalk at all: it re-checks the SAME source the board's own
claim came from (Johnston's own delinquent-tax file), joined by the crosswalk's own LEGACY parcel
id (raw['johnston_delinquent_tax_crosswalk']['legacy_parcel']), already recorded on the row by
that scraper. The owner/address match to the modern PIN already happened once, when the crosswalk
first resolved this row; this verifier never repeats that NC OneMap lookup, it just re-reads
Johnston's own file to see whether the SAME legacy parcel is still delinquent today.

NOT a per-row fetch. Johnston publishes ONE file for the whole county (live-confirmed 2026-12-02:
539 parcels, a few hundred KB). Loaded once per sweep run (weakref-keyed by the sweep's own
client, the SAME shape tax_lien_craven._RUNS / tax_lien_pickens.lists_for already use for their
own bulk sources), re-parsed with the scraper's own pure parse_delinquent_csv() /
aggregate_by_parcel(), and joined locally by legacy parcel id.

ENCODING TRAP (live-confirmed 2026-12-02, the reason this verifier adds Fetcher.get_bytes()
instead of reusing get_text() like every sibling tax_lien verifier here). Johnston's own .txt
export is UTF-16 with a BOM. httpx's `.text` auto-detection (what get_text() returns) decodes it
as UTF-8 regardless of the BOM: a live GET of the real file during this investigation came back
as `'��T\x00a\x00x\x00y\x00e\x00a\x00r\x00,\x00...'` through get_text()'s own decoding
-- every real character gets a stray NUL byte, the header never matches "Taxyear,...", and
parse_delinquent_csv() (which expects to .decode("utf-16") raw BYTES itself, exactly like the
scraper's own fetch()) would silently see garbage. get_bytes() (added to Fetcher/ReplayFetcher by
this same change) is the only correct way to read this file through the verifier framework.

APPLIES. Any NC Johnston row carrying the crosswalk's own raw['johnston_delinquent_tax_crosswalk']
block -- never a row some OTHER Johnston producer flagged for multi_year_delinquent_tax /
two_year_delinquent / tax_aging_surfaced on its own (this verifier cannot speak for a claim it did
not make). In practice this never overlaps tax_lien_johnston.py's own rows either: that verifier's
_PARCEL_RE rejects every 12-digit PIN outright (its own module doc), and this verifier's own
raw-block gate is independent of parcel_id shape anyway -- see
test_no_other_discovered_verifier_claims_the_same_johnston_crosswalk_rows below.

VERDICTS (mirrors tax_lien_craven.py's own rule, for the identical reason: by construction every
row this verifier ever checks was ALREADY confirmed delinquent at some past checked_at, via this
EXACT same live file -- never inferred -- so "refuted", the claim was never true, cannot apply):
  confirmed    the legacy parcel is still in the live file today, with at least one MATURED
               (tax_calendar.completed_delinquent_years) unpaid levy year summing to > 0.
  stale        the legacy parcel is no longer in the live file (paid off / removed from the
               roll), or every matured year on it now sums to $0 -- paid since the crosswalk's
               own snapshot. A legacy parcel whose only unpaid-looking year has NOT matured yet
               (not_yet_delinquent) is also stale, never confirmed: this source's "Delinquent
               Taxes" file is itself re-read fresh, not trusted on the scraper's own past label.
  unconfirmed  the row carries no usable legacy_parcel (parcel_unresolvable), or the live file
               could not be reached/parsed (file_unavailable).
  refuted      never, same rule as tax_lien_craven.

Evidence is a whitelist (public ledger): the legacy parcel id (a public county roll identifier,
not a person's name) and amounts/years only -- no owner name, no address.
"""
from __future__ import annotations

import asyncio
import weakref
from datetime import date
from typing import Any, Optional

from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly, same cadence as tax_lien_craven
RETRY_DAYS = 7          # an unreadable file is retried after a week
SOURCE = "www.johnstonnc.gov/tax2 (Johnston County NC delinquent-tax file)"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "NC", "Johnston"
#: scrapers.counties_nc.johnston_delinquent_tax_crosswalk.RAW_KEY, duplicated on purpose --
#: applies() is on the sweep's hot path for every row in the board, so it must not import the
#: scraper module (BaseScraper, the NC OneMap query helpers) just to read one string constant.
RAW_KEY = "johnston_delinquent_tax_crosswalk"

_NAME = __name__.rsplit(".", 1)[-1]


def _crosswalk_mod():
    """scrapers.counties_nc.johnston_delinquent_tax_crosswalk, imported on first use (the
    registry imports every verifier; the full scraper stack must not load in just to answer
    applies() -- same discipline tax_lien_alamance._ats() already uses for its own enrichment
    module). Reused here (not reimplemented, unlike tax_lien_craven's own _compact_pid): parsing
    this file's exact UTF-16/Excel-formula shape is fragile, single-correct-answer logic with no
    safety value in a second, independently-drifting copy, the same call tax_lien_alamance.py
    already made for its own vendor's owner/PARID matching functions."""
    from ...scrapers.counties_nc import johnston_delinquent_tax_crosswalk as m
    return m


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    return (str(tc.g(row, "state") or "").strip().upper() == STATE
            and str(tc.g(row, "county") or "").strip().lower() == COUNTY.lower()
            and _own_claim(row) is not None)


class _Roll:
    __slots__ = ("by_parcel", "error")

    def __init__(self) -> None:
        self.by_parcel: dict[str, dict] = {}
        self.error: Optional[str] = None


async def _load(client: Any) -> _Roll:
    """The county's own current delinquent-tax file, fetched and aggregated fresh -- the SAME
    two-step fetch (files page -> dated CSV link -> the file itself) and the SAME pure parse the
    scraper's own fetch() does, rebuilt here against the sweep's own client (get_text/get_bytes)
    rather than the scraper's own httpx client, so the Fetcher's pacing and capture apply, like
    every other verifier."""
    out = _Roll()
    m = _crosswalk_mod()
    try:
        html = await client.get_text(m.FILES_PAGE_URL)
        file_url = m.extract_file_url(html)
        if not file_url:
            out.error = "files_page_no_link"
            return out
        data = await client.get_bytes(file_url)
        rows = m.parse_delinquent_csv(data)
        out.by_parcel = m.aggregate_by_parcel(rows)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        out.error = f"{type(exc).__name__}: {str(exc)[:200]}"
    return out


#: client -> _Roll | asyncio.Task: one load per sweep run (the sweep makes one client per run),
#: shared by every Johnston crosswalk row this run checks -- same shape as tax_lien_craven._RUNS.
_RUNS: "weakref.WeakKeyDictionary[Any, Any]" = weakref.WeakKeyDictionary()


async def _roll_for(client: Any) -> _Roll:
    """The sweep's own per-run cache (one load shared by every Johnston crosswalk row this run
    checks), identical shape to tax_lien_craven._delinquent_for / tax_lien_pickens.lists_for."""
    try:
        per = _RUNS.get(client)
    except TypeError:
        per = None
    if isinstance(per, _Roll):
        return per
    loop = asyncio.get_running_loop()
    if not (isinstance(per, asyncio.Task) and per.get_loop() is loop):
        per = loop.create_task(_load(client))
        try:
            _RUNS[client] = per
        except TypeError:
            pass

        def _done(t: "asyncio.Task", client=client) -> None:
            if not t.cancelled() and t.exception() is None:
                try:
                    _RUNS[client] = t.result()
                except TypeError:
                    pass
        per.add_done_callback(_done)
    return await asyncio.shield(per)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    blk = _own_claim(row)
    legacy = str((blk or {}).get("legacy_parcel") or "").strip()
    if not legacy:
        return _res("unconfirmed", {"reason": "parcel_unresolvable"})

    roll = await _roll_for(client)
    if roll.error:
        return _res("unconfirmed", {"reason": "file_unavailable", "file_error": roll.error,
                                    "legacy_parcel": legacy})

    ev: dict[str, Any] = {"legacy_parcel": legacy, "parcels_in_pool": len(roll.by_parcel)}
    rec = roll.by_parcel.get(legacy)
    if rec is None:
        ev["reason"] = "not_in_current_delinquent_file"
        return _res("stale", ev)

    by_year = rec.get("delinquent_by_year") or {}
    years = sorted(int(y) for y in by_year if str(y).isdigit())
    matured = completed_delinquent_years(years, STATE, COUNTY, today)
    if not matured:
        ev["reason"] = "not_yet_delinquent"
        return _res("stale", ev)

    total_due = round(sum(by_year.get(y, 0.0) for y in matured), 2)
    ev.update(years=matured, years_delinquent=len(matured), total_due=total_due,
             under_500=total_due < 500.0, balance_under_25=total_due < tc.DE_MINIMIS)
    if total_due > 0:
        return _res("confirmed", ev)
    ev["reason"] = "paid_since_snapshot"
    return _res("stale", ev)
