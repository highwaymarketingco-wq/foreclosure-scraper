"""tax_lien, SC counties billing on CORE's "eGov" white-label payment platform
(corebtpay.com): is this parcel's delinquent property tax still owed, re-checked against the
SAME live source the claim came from. One tenant today: GREENWOOD.

WHY THIS EXISTS (2026-12-02 gap_matrix atty_tax_verified_confirmed investigation, SC/Greenwood,
41,345 applicable rows, 0 confirmed). scrapers/counties_sc/greenwood_corebtpay_delinquent_tax.py
already sweeps the county's corebtpay.com portal and already writes
raw['multi_year_delinquent_tax'] / raw['two_year_delinquent'] / raw['tax_owed'] (confirmed
working and generically surfaced into tax_aging_surfaced by enrichment_tax_aging.py -- that part
of this same gap_matrix cell needed no fix, see project_greenwood_tax_aging_stale_snapshot_
atty_real_gap_2026-12-02.md). But atty_tax_verified_confirmed's Spec in scripts/gap_matrix.py has
NO producers tuple at all -- it is driven purely by ledger="tax_lien" verdicts from
verification_sweep.py -- and no verifier module existed for this vendor/county at all
(verification/verifiers/ only had an unrelated condemned_greenwood.py).

THE SOURCE'S REAL SHAPE, and why this is neither tax_lien_craven's bulk-WHERE-clause pattern nor
tax_lien_johnston_crosswalk's single-small-file pattern. corebtpay.com has NO "browse the whole
roll" option (module docstring of the scraper: only a Last-Name-prefix search or an Account-Number
search) -- the scraper itself has to sweep all 676 two-letter name prefixes, a run measured in
hours, to build its own picture. Re-running that whole sweep per verified row would be absurd.
But the SAME search form ALSO accepts `ebillSearch_accountNumFld`, and -- live-confirmed
2026-12-02, not assumed -- it is a PREFIX match on the full bill-level Account Number, the exact
same prefix semantics as the name field. The scraper's own `_parcel_prefix()` already establishes
that a parcel's STABLE id is its latest Account Number with the trailing 2-digit tax-year suffix
stripped (see that module's "YEAR-SUFFIX DISCOVERY"). Searching `ebillSearch_accountNumFld=<that
stable parcel id>` (no year suffix) therefore returns EVERY bill-year on file for exactly that one
parcel in a single POST -- live-confirmed against the scraper's own documented example parcel
(671445000 -> the 2017/2018/2019 SMITH JAMES M bills, still live and unpaid today) and against a
fresh, unrelated 2-letter sweep ("SM": 657 real unpaid rows today, 8 of them genuinely
multi-year). This is the real per-row targeted-query shape, not a bulk cache: one POST per
verified row, the SAME session reused across a sweep run's many rows (so the cost is one new
TLS/cookie session per run, not per row -- same shape tax_lien_billtrax._run/_post already use for
this exact vendor family of "search form, no bulk export" SC tax sites).

A prefix match on a parcel id risks matching a DIFFERENT, longer parcel number that happens to
start with the same digits (e.g. parcel "123456" vs an unrelated parcel whose own id is
"12345678"). This verifier does not trust the search response at face value: every returned row
is re-checked with the scraper's own `_parcel_prefix()` and only kept if it resolves to EXACTLY
this row's parcel id -- see `_matching_rows()`.

VERDICTS, and why there is no `refuted` branch (mirrors tax_lien_craven.py / tax_lien_johnston_
crosswalk.py for the identical reason: `applies()` matches ONLY rows carrying the scraper's OWN
block, so by construction every row this verifier ever checks was ALREADY confirmed delinquent at
some past checked_at via this EXACT live source -- never inferred. "Refuted" (never true) cannot
apply):
  confirmed    this parcel id still appears in a live, targeted account-number search with at
               least one MATURED (tax_calendar.completed_delinquent_years) unpaid bill-year
               summing to > 0.
  stale        the parcel id search returns nothing, or every matured bill-year on it now reads
               Paid/$0 -- the delinquency was real when claimed (the same corebtpay search already
               proved it) and is resolved now.
  unconfirmed  no usable parcel id on the row, or the live search could not be reached/parsed.
  refuted      never, same rule as the sibling verifiers above.

Evidence is a whitelist (public ledger): the parcel id (a public county roll identifier, not a
person's name) and amounts/years only -- no owner name, no address.
"""
from __future__ import annotations

import weakref
from datetime import date
from typing import Any, Optional

from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly, same cadence as sibling tax verifiers
RETRY_DAYS = 7          # an unreadable portal is retried after a week
SOURCE = "greenwoodco.corebtpay.com"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "SC", "Greenwood"
#: scrapers.counties_sc.greenwood_corebtpay_delinquent_tax.SLUG, duplicated on purpose -- applies()
#: is on the sweep's hot path for every row in the board, so it must not import the full scraper
#: module (BaseScraper, httpx) just to read one string constant. Same discipline tax_lien_craven's
#: ROLL_KEY / tax_lien_johnston_crosswalk's RAW_KEY already use.
ROLL_KEY = "counties_sc.greenwood_corebtpay_delinquent_tax"
RAW_KEY = "greenwood_corebtpay_delinquent_tax"

SITE_URL = "https://greenwoodco.corebtpay.com/egov/apps/bill/pay.egov"
SEARCH_URL = SITE_URL + "?view=search;itemid=1"
TIMEOUT_S = 60.0

_NAME = __name__.rsplit(".", 1)[-1]


def _scraper_mod():
    """scrapers.counties_sc.greenwood_corebtpay_delinquent_tax, imported on first use -- the
    registry imports every verifier; the full scraper stack (BaseScraper, httpx, the sweep logic)
    must not load in just to answer applies(). Reuses that module's own _parse_search_table /
    _parcel_prefix (fragile, single-correct-answer HTML parsing with no safety value in a second,
    independently-drifting copy) -- same call tax_lien_johnston_crosswalk._crosswalk_mod() already
    makes for its own scraper's pure parse functions."""
    from ...scrapers.counties_sc import greenwood_corebtpay_delinquent_tax as m
    return m


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    return (str(tc.g(row, "state") or "").strip().upper() == STATE
            and str(tc.g(row, "county") or "").strip().lower() == COUNTY.lower()
            and _own_claim(row) is not None)


def parcel_id_of(row: Any) -> Optional[str]:
    """The row's own stable parcel id -- the scraper sets Listing.parcel_id to the identical
    value it stores as raw['greenwood_corebtpay_delinquent_tax']['parcel_id'] (both come from the
    same `_parcel_prefix()` call), so either is a correct source; tc.g(row, "parcel_id") matches
    the convention every sibling tax_lien verifier here already uses."""
    pid = str(tc.g(row, "parcel_id") or "").strip()
    return pid or None


def _matching_rows(search_rows: list[dict], pid: str, m) -> list[dict]:
    """Every row (paid or unpaid) whose OWN `_parcel_prefix()` resolves to exactly `pid` -- a
    defensive re-check against the prefix-match search returning a different, longer parcel id
    that merely starts with the same digits (module docstring). Does NOT filter on paid status
    here: `verify()` needs to tell "this parcel has no record at all in a fresh search" (stale,
    not_in_current_search) apart from "it has a record but every matured bill is now Paid" (also
    stale, but paid_since_snapshot) -- the same two-reason split tax_lien_johnston_crosswalk
    makes, which collapses to one reason if paid/unpaid filtering happens before this point."""
    out = []
    for r in search_rows:
        resolved, _ = m._parcel_prefix(r["account"], r["tax_year"])
        if resolved == pid:
            out.append(r)
    return out


class _Session:
    __slots__ = ("session", "cm", "error")

    def __init__(self) -> None:
        self.session: Any = None
        self.cm: Any = None
        self.error: Optional[str] = None


#: client -> _Session: one cookie session opened lazily per sweep run (the sweep makes one client
#: per run), reused across every Greenwood corebtpay row this run checks -- same shape
#: tax_lien_billtrax._run's lazily-opened form_session.
_RUNS: "weakref.WeakKeyDictionary[Any, _Session]" = weakref.WeakKeyDictionary()


def _run(client: Any) -> _Session:
    try:
        sess = _RUNS.get(client)
    except TypeError:
        sess = None
    if sess is None:
        sess = _Session()
        try:
            _RUNS[client] = sess
        except TypeError:
            pass
    return sess


async def _search(client: Any, pid: str) -> list[dict]:
    """POST the search form's account-number field with the bare parcel id (no year suffix) --
    live-confirmed 2026-12-02 to return every bill-year on file for exactly that parcel in one
    request (module docstring). Opens one cookie session per sweep run, reused across rows."""
    run = _run(client)
    if run.session is None:
        cm = client.form_session()
        run.session, run.cm = await cm.__aenter__(), cm
    body = {
        "itemid": "1", "view": "search", "eGov_functionJS": "Find Account", "from": "",
        "ebillSearch_accountNumFld": pid, "eGov_function": "Find Account",
    }
    resp = await run.session.post_form(SEARCH_URL, body, timeout=TIMEOUT_S)
    if resp.status in (403, 429):
        raise RuntimeError(f"HTTP {resp.status}: the host refused the request")
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    m = _scraper_mod()
    return m._parse_search_table(resp.text)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    pid = parcel_id_of(row)
    if not pid:
        return _res("unconfirmed", {"reason": "parcel_unresolvable",
                                    "parcel_id": tc.g(row, "parcel_id")})
    m = _scraper_mod()
    try:
        search_rows = await _search(client, pid)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        return _res("unconfirmed", {"reason": "fetch_failed", "parcel_id": pid,
                                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    matched = _matching_rows(search_rows, pid, m)
    all_years = sorted({r["tax_year"] for r in matched})
    ev: dict[str, Any] = {"parcel_id": pid, "bills_found": len(matched), "all_years": all_years}
    if not matched:
        ev["reason"] = "not_in_current_search"
        return _res("stale", ev)
    unpaid = [r for r in matched if r.get("unpaid") and r.get("amount") and r["amount"] > 0]
    unpaid_years = sorted({r["tax_year"] for r in unpaid})
    matured = completed_delinquent_years(unpaid_years, STATE, COUNTY, today)
    if not matured:
        ev["reason"] = "not_yet_delinquent" if unpaid else "paid_since_snapshot"
        return _res("stale", ev)
    total_due = round(sum(r["amount"] for r in unpaid if r["tax_year"] in matured), 2)
    ev.update(years=matured, years_delinquent=len(matured), total_due=total_due,
             under_500=total_due < 500.0, balance_under_25=total_due < tc.DE_MINIMIS)
    if total_due > 0:
        return _res("confirmed", ev)
    ev["reason"] = "paid_since_snapshot"
    return _res("stale", ev)
