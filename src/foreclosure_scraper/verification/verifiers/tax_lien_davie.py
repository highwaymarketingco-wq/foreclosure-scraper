"""tax_lien_davie v1 (Davie County NC's maps.daviecountync.gov/itsnet/TaxBill.aspx "Tax Bill
Search", by owner NAME then narrowed to this row's own parcel): is there a real delinquent
property-tax balance on this parcel, re-checked live against the SAME portal
enrichment_davie_tax_search.py already reads?

WHY THIS EXISTS (2026-12-02/03, gap_matrix NC/Davie tax_aging_surfaced (~638 rows) +
atty_tax_verified_confirmed (~196 rows) research pass, both 0% built). atty_tax_verified_
confirmed's own Spec (scripts/gap_matrix.py) carries NO producers tuple at all -- like every
sibling tax_lien cell, it is driven purely by a ledger="tax_lien" 'confirmed' verdict from
verification_sweep.py -- and no verifier module existed for this county at all. See
enrichment_davie_tax_search.py's own docstring for the live site shape, the name-search-plus-
token-filter design (and why a direct PIN/Parcel-Number search, which the research pass expected
to work, does not, live-reverified), and the known pagination limitation this verifier also
respects (never downgrading a real claim on a read it knows may be incomplete).

VERDICTS (same shape/meaning as every sibling tax verifier's own four; applies() only ever
matches a row already claiming property-tax delinquency, so there is no 'refuted' branch -- a
claim this verifier checks was never inferred by this module itself):
  confirmed    the owner's live name search, narrowed to this row's own parcel
               (enrichment_davie_tax_search.rows_for_parcel), answers a bill, with a balance,
               for at least one MATURED (tax_calendar.completed_delinquent_years) levy year.
  stale        the name search (fully read -- no further GridView page, module doc) answers no
               bill at all for this parcel, or every matured year on it now reads paid ($0.00).
  unconfirmed  no usable (shape-matched) parcel id or two-token owner name on the row, the live
               fetch/parse itself failed, or this parcel's bill may be sitting on a GridView page
               this verifier did not read (has_next_page) -- never guessed either way.
  refuted      never (see above).

Evidence is a whitelist (public ledger): the parcel id and amounts/years only -- no owner name,
no address.
"""
from __future__ import annotations

import weakref
from datetime import date
from typing import Any, Optional

from ... import enrichment_davie_tax_search as dts
from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly, same cadence as sibling tax verifiers
RETRY_DAYS = 7          # an unreadable portal is retried after a week
SOURCE = "maps.daviecountync.gov"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "NC", "Davie"
#: enrichment_davie_tax_search.SRC_KEY, duplicated on purpose -- applies() is on the sweep's hot
#: path for every row in the board, same discipline tax_lien_watauga's own RAW_KEY already uses.
RAW_KEY = "davie_delinquent_tax"

_NAME = __name__.rsplit(".", 1)[-1]


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    pid = str(tc.g(row, "parcel_id") or "").strip()
    owner = tc.g(row, "owner_name")
    return bool(
        str(tc.g(row, "state") or "").strip().upper() == STATE
        and str(tc.g(row, "county") or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and dts.parcel_shape_ok(pid)
        and dts.split_owner_name(owner) is not None
        and tc.claims_property_tax(row, _own_claim(row) is not None)
    )


class _Session:
    __slots__ = ("session", "cm")

    def __init__(self) -> None:
        self.session: Any = None
        self.cm: Any = None


#: client -> _Session: one cookie session opened lazily per sweep run (the sweep makes one
#: client per run), reused across every Davie row this run checks -- the VIEWSTATE tokens
#: themselves are NOT cached here (enrichment_davie_tax_search's own module doc: this module
#: never risks reusing a stale one), only the cookie jar is. Same shape as
#: tax_lien_watauga._RUNS / tax_lien_corebtpay._RUNS.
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


async def _search(client: Any, last: str, first: str) -> tuple[list[dict], bool]:
    """One live search: GET the form for FRESH tokens, POST the owner's name (every other field
    blank, dts.post_body() -- the SAME body enrich_davie_tax_search()'s own fetch_rows() builds,
    reused rather than hand-duplicated), parse the result. The cookie session is opened once per
    sweep run and reused across rows; the GET+POST pair itself happens every row, matching
    enrichment_davie_tax_search.fetch_rows()'s own live-confirmed shape exactly."""
    run = _run(client)
    if run.session is None:
        cm = client.form_session()
        run.session, run.cm = await cm.__aenter__(), cm
    g = await run.session.get(dts.BASE_URL)
    if g.status in (403, 429):
        raise RuntimeError(f"HTTP {g.status}: the host refused the request")
    if g.status != 200:
        raise RuntimeError(f"HTTP {g.status}")
    data = dts.post_body(last, first, g.text)
    p = await run.session.post_form(dts.BASE_URL, data)
    if p.status in (403, 429):
        raise RuntimeError(f"HTTP {p.status}: the host refused the request")
    if p.status != 200:
        raise RuntimeError(f"HTTP {p.status}")
    return dts._parse_rows(p.text), dts.has_next_page(p.text)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    pid = str(tc.g(row, "parcel_id") or "").strip()
    split = dts.split_owner_name(tc.g(row, "owner_name"))
    if not (dts.parcel_shape_ok(pid) and split):
        return _res("unconfirmed", {"reason": "parcel_unresolvable", "parcel_id": pid or None})
    last, first = split
    try:
        all_rows, more = await _search(client, last, first)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        return _res("unconfirmed", {"reason": "fetch_failed", "parcel_id": pid,
                                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    matched = dts.rows_for_parcel(all_rows, pid)
    if not matched:
        if more:
            # module doc, PAGINATION: this parcel's bill may be sitting on a page this verifier
            # never read -- never guess stale on an incomplete read.
            return _res("unconfirmed", {"reason": "page_truncated", "parcel_id": pid})
        return _res("stale", {"reason": "not_in_current_search", "parcel_id": pid,
                              "bills_found": 0})
    all_years = sorted({r["year"] for r in matched})
    ev: dict[str, Any] = {"parcel_id": pid, "bills_found": len(matched), "all_years": all_years}
    unpaid = [r for r in matched if r.get("status") == "unpaid" and r.get("total_due")
             and r["total_due"] > 0]
    unpaid_years = sorted({r["year"] for r in unpaid})
    matured = completed_delinquent_years(unpaid_years, STATE, COUNTY, today)
    if not matured:
        ev["reason"] = "not_yet_delinquent" if unpaid else "paid_since_snapshot"
        return _res("stale", ev)
    total_due = round(sum(r["total_due"] for r in unpaid if r["year"] in matured), 2)
    ev.update(years=matured, years_delinquent=len(matured), total_due=total_due,
             under_500=total_due < 500.0, balance_under_25=total_due < tc.DE_MINIMIS)
    if total_due > 0:
        return _res("confirmed", ev)
    ev["reason"] = "paid_since_snapshot"
    return _res("stale", ev)
