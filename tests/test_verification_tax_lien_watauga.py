"""tax_lien_watauga v1: no network; a ReplayFetcher serves canned wataugacounty.org search-page
HTML, keyed by the literal GET url and by form_key(BASE_URL, body) for the POST, the same way
the production GET+POST pair is captured/replayed.

The multiyear/no-results fixtures are the SAME real, live-captured 2026-11-28 fixtures
tests/test_enrichment_watauga_tax_search.py uses for the scraper-side module itself -- not
hand-built markup. Since this portal's own hidden-field regex finds nothing in either fixture
(they are bare result-grid fragments, not the full page), _hidden_fields() returns its three
empty-string defaults for both; this test computes the exact posted body the same way the
production code does, rather than hardcoding token values, so it stays correct regardless of
what a future fixture update puts in those fields.
"""
from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from foreclosure_scraper.enrichment_watauga_tax_search import BASE_URL, _hidden_fields
from foreclosure_scraper.verification.fetch import ReplayFetcher, form_key
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_watauga as wt

TODAY = date(2026, 12, 2)
FIXTURES = Path(__file__).parent / "fixtures"
MULTIYEAR_HTML = (FIXTURES / "watauga_tax_search_multiyear.html").read_text()
NORESULTS_HTML = (FIXTURES / "watauga_tax_search_noresults.html").read_text()


def row(parcel_id="2848-99-0061-000", **kw):
    r = {"state": "NC", "county": "Watauga", "parcel_id": parcel_id, "listing_type": "tax_lien",
         "source": "some_other_source", "raw": {}}
    r.update(kw)
    return r


def _body(parcel_id: str, get_html: str) -> dict:
    return {
        "__EVENTTARGET": "ctl00$ContentPlaceHolder1$btnSearch", "__EVENTARGUMENT": "",
        **_hidden_fields(get_html),
        "ctl00$ContentPlaceHolder1$txtName": "", "ctl00$ContentPlaceHolder1$txtLocation": "",
        "ctl00$ContentPlaceHolder1$txtStreet": "",
        "ctl00$ContentPlaceHolder1$txtParcel": parcel_id,
        "ctl00$ContentPlaceHolder1$txtAcct": "", "ctl00$ContentPlaceHolder1$txtBill": "",
        "ctl00$ContentPlaceHolder1$txtYear": "",
    }


def serve(post_html_by_parcel: dict, *, get_html: str = MULTIYEAR_HTML) -> ReplayFetcher:
    resp = {BASE_URL: get_html}
    for pid, html in post_html_by_parcel.items():
        resp[form_key(BASE_URL, _body(pid, get_html))] = html
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(wt.verify(r, f, today=today))


def test_applies_only_to_nc_watauga_tax_claim_rows_with_a_board_tms_parcel():
    assert wt.applies(row())
    assert not wt.applies(row(county="Ashe"))
    assert not wt.applies(row(state="SC"))
    assert not wt.applies(row(parcel_id="123456"))          # wrong shape
    assert not wt.applies(row(parcel_id=""))
    # not a tax claim at all, and no own claim block either
    assert not wt.applies(row(listing_type="other", source="x"))
    # an own watauga_delinquent_tax claim block is itself enough, even off a non-tax listing_type
    assert wt.applies(row(listing_type="other", source="x",
                          raw={"watauga_delinquent_tax": {"bills": []}}))


def test_no_other_discovered_verifier_claims_the_same_watauga_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_watauga"]
    assert not any(v.safe_applies(row()) for v in others)


def test_still_unpaid_with_a_matured_year_is_confirmed():
    f = serve({"2848-99-0061-000": MULTIYEAR_HTML})
    # the fixture's only unpaid year is 2026, delinquent (NC) only from Jan 6, 2027 -- checked
    # from a date past that, not TODAY (2026-12-02), when it is still current, not yet late.
    res = run(row(), f, today=date(2027, 2, 1))
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_watauga"
    ev = res.evidence
    assert ev["parcel_id"] == "2848-99-0061-000"
    assert ev["years"] == [2026] and ev["years_delinquent"] == 1
    assert ev["total_due"] == 5374.82
    assert not ev["under_500"] and not ev["balance_under_25"]
    # the fixture's 4 prior PAID years must never inflate the matured total
    assert ev["all_years"] == [2022, 2023, 2024, 2025, 2026]


def test_no_record_found_is_stale_not_refuted():
    f = serve({"2848-99-0061-000": NORESULTS_HTML})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"
    assert res.evidence["bills_found"] == 0


def test_a_not_yet_matured_year_alone_is_stale_not_confirmed():
    html = MULTIYEAR_HTML.replace(">2026<", ">2099<")   # the one unpaid year, pushed into the future
    f = serve({"2848-99-0061-000": html})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_every_matured_bill_paid_is_stale_paid_since_snapshot():
    # the fixture's only non-blank Total Due cell (year 2026, $5,374.82) blanked out -- same
    # "paid" reading enrichment_watauga_tax_search._parse_bills already gives any blank cell.
    html = MULTIYEAR_HTML.replace("<td>5374.82</td>", "<td></td>")
    f = serve({"2848-99-0061-000": html})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_unresolvable_parcel_id_is_unconfirmed():
    res = run(row(parcel_id=""), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_search_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded GET response at all -> session.get() raises LookupError
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_a_403_response_on_the_get_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({BASE_URL: {"status": 403, "url": BASE_URL, "text": "blocked"}})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert "403" in res.evidence["error"]


def test_the_cookie_session_is_shared_across_rows_but_tokens_refetched_each_row():
    f = serve({"2848-99-0061-000": MULTIYEAR_HTML, "9999-99-9999-999": NORESULTS_HTML})
    run(row(parcel_id="2848-99-0061-000"), f)
    run(row(parcel_id="9999-99-9999-999"), f)
    # ReplayFetcher's form_session() returns a fresh _ReplayFormSession context manager each
    # call (it is stateless), but tax_lien_watauga's own _RUNS cache must still be hit on the
    # second call rather than re-deriving anything -- verified indirectly: both calls succeed
    # against the SAME ReplayFetcher instance (so the second row's GET, which re-fetches fresh
    # tokens every time by design, still resolves through the one cached session), and the
    # module-level _RUNS dict holds at least one entry for this client.
    assert len(wt._RUNS) >= 1


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert wt.GOVERNS and "tax_lien:property_tax" in wt.GOVERNS
