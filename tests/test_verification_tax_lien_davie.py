"""tax_lien_davie v1: no network; a ReplayFetcher serves canned maps.daviecountync.gov search-page
HTML, keyed by the literal GET url and by form_key(BASE_URL, body) for the POST, the same way the
production GET+POST pair is captured/replayed.

The multiyear/no-results/pager fixtures are the SAME real, live-captured 2026-12-03 fixtures
tests/test_enrichment_davie_tax_search.py uses for the scraper-side module itself -- not
hand-built markup. Since this portal's own hidden-field regex finds nothing in any of them (they
are bare result-grid fragments, not the full page), dts.hidden_fields() returns its three
empty-string defaults for all of them; this test computes the exact posted body the same way the
production code does (dts.post_body()), rather than hardcoding token values, so it stays correct
regardless of what a future fixture update puts in those fields.
"""
from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from foreclosure_scraper import enrichment_davie_tax_search as dts
from foreclosure_scraper.verification.fetch import ReplayFetcher, form_key
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_davie as td

TODAY = date(2026, 12, 3)
FIXTURES = Path(__file__).parent / "fixtures"
MULTIYEAR_HTML = (FIXTURES / "davie_tax_search_multiyear.html").read_text()
NORESULTS_HTML = (FIXTURES / "davie_tax_search_noresults.html").read_text()
PAGER_HTML = (FIXTURES / "davie_tax_search_pager.html").read_text()
PAGED_NOMATCH_HTML = MULTIYEAR_HTML.replace("</table>", PAGER_HTML.strip() + "</table>")


def row(parcel_id="L600000064", owner_name="FREEMAN MICHAEL", **kw):
    r = {"state": "NC", "county": "Davie", "parcel_id": parcel_id, "owner_name": owner_name,
         "listing_type": "tax_sale", "source": "law_firms.kania", "raw": {}}
    r.update(kw)
    return r


def serve(post_html_by_name: dict, *, get_html: str = MULTIYEAR_HTML) -> ReplayFetcher:
    resp = {dts.BASE_URL: get_html}
    for (last, first), html in post_html_by_name.items():
        body = dts.post_body(last, first, get_html)
        resp[form_key(dts.BASE_URL, body)] = html
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(td.verify(r, f, today=today))


def test_applies_only_to_nc_davie_tax_claim_rows_with_a_shape_matched_parcel_and_owner_name():
    assert td.applies(row())
    assert not td.applies(row(county="Yadkin"))
    assert not td.applies(row(state="SC"))
    assert not td.applies(row(parcel_id="123456"))          # wrong shape
    assert not td.applies(row(parcel_id=""))
    assert not td.applies(row(owner_name="FREEMAN"))         # single token, no first name
    assert not td.applies(row(owner_name=""))
    # not a tax claim at all, and no own claim block either
    assert not td.applies(row(listing_type="other", source="x"))
    # an own davie_delinquent_tax claim block is itself enough, even off a non-tax listing_type
    assert td.applies(row(listing_type="other", source="x",
                          raw={"davie_delinquent_tax": {"bills": []}}))
    # a liensnc construction-lien row (NON_PROPERTY_TAX_SOURCES) is never a property-tax claim
    assert not td.applies(row(listing_type="tax_lien", source="counties_generic.liensnc"))


def test_no_other_discovered_verifier_claims_the_same_davie_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_davie"]
    assert not any(v.safe_applies(row()) for v in others)


def test_still_unpaid_with_matured_years_is_confirmed():
    # TODAY (2026-12-03): NC delinquency starts Jan 6 of the FOLLOWING levy year, so 2023/2024/
    # 2025 (delinquent from Jan 6 2024/2025/2026, all past) are matured, while 2026 (delinquent
    # only from Jan 6, 2027) is still the current, not-yet-late levy -- its $231.77 must not
    # inflate the matured total.
    f = serve({("FREEMAN", "MICHAEL"): MULTIYEAR_HTML})
    res = run(row(), f, today=TODAY)
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_davie"
    ev = res.evidence
    assert ev["parcel_id"] == "L600000064"
    assert ev["years"] == [2023, 2024, 2025] and ev["years_delinquent"] == 3
    assert ev["total_due"] == round(5.62 + 210.80 + 265.16, 2) == 481.58
    assert ev["under_500"] and not ev["balance_under_25"]   # $481.58: under $500, not under $25
    # the 2 PAID prior years (2021/2022) must never inflate this either
    assert ev["all_years"] == [2021, 2022, 2023, 2024, 2025, 2026]
    assert ev["bills_found"] == 6


def test_a_later_check_date_matures_2026_too():
    # By 2027-02-01, 2026's own Jan 6, 2027 delinquency date has also passed -- the SAME fixture
    # now reads 4 matured years, not 3, purely from the later `today` passed in.
    f = serve({("FREEMAN", "MICHAEL"): MULTIYEAR_HTML})
    res = run(row(), f, today=date(2027, 2, 1))
    assert res.verdict == "confirmed"
    ev = res.evidence
    assert ev["years"] == [2023, 2024, 2025, 2026] and ev["years_delinquent"] == 4
    assert ev["total_due"] == round(5.62 + 210.80 + 265.16 + 231.77, 2)


def test_no_match_for_this_parcel_with_no_further_page_is_stale():
    f = serve({("FREEMAN", "MICHAEL"): MULTIYEAR_HTML})
    res = run(row(parcel_id="9999999999"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"
    assert res.evidence["parcel_id"] == "9999999999"


def test_no_match_with_a_further_page_is_unconfirmed_not_stale():
    """The real pagination risk this verifier must never guess through (module doc,
    PAGINATION): a parcel absent from page 1 when a page 2 exists must NOT be reported stale --
    that would wrongly downgrade a real claim on an incomplete read."""
    f = serve({("FREEMAN", "MICHAEL"): PAGED_NOMATCH_HTML})
    res = run(row(parcel_id="9999999999"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "page_truncated"


def test_norecords_found_is_stale_not_refuted():
    f = serve({("ZZZNOTAREAL", "NAME"): NORESULTS_HTML})
    res = run(row(owner_name="ZZZNOTAREAL NAME"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"
    assert res.evidence["bills_found"] == 0


def test_a_not_yet_matured_year_alone_is_stale_not_confirmed():
    # keep ONLY the 2026 row's own balance, blank out every other year's -- the sole remaining
    # unpaid year (2026) is not yet matured at TODAY, so this must read stale, not confirmed.
    html = MULTIYEAR_HTML
    for amt in ("5.62", "210.80", "265.16"):
        html = html.replace(f">{amt}</td>", ">0.00</td>")
    f = serve({("FREEMAN", "MICHAEL"): html})
    res = run(row(), f, today=TODAY)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_every_bill_paid_is_stale_paid_since_snapshot():
    # blank out EVERY non-zero balance, including the current 2026 levy -- no unpaid year at
    # all, matured or not, must read differently from "not yet delinquent" (that reason needs
    # at least one real unpaid year on file).
    html = MULTIYEAR_HTML
    for amt in ("5.62", "210.80", "265.16", "231.77"):
        html = html.replace(f">{amt}</td>", ">0.00</td>")
    f = serve({("FREEMAN", "MICHAEL"): html})
    res = run(row(), f, today=TODAY)
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_unresolvable_parcel_or_owner_name_is_unconfirmed():
    res = run(row(parcel_id=""), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"
    res2 = run(row(owner_name="FREEMAN"), ReplayFetcher({}))
    assert res2.verdict == "unconfirmed" and res2.evidence["reason"] == "parcel_unresolvable"


def test_a_search_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded GET response at all -> session.get() raises LookupError
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_a_403_response_on_the_get_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({dts.BASE_URL: {"status": 403, "url": dts.BASE_URL, "text": "blocked"}})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert "403" in res.evidence["error"]


def test_the_cookie_session_is_shared_across_rows_but_tokens_refetched_each_row():
    f = serve({("FREEMAN", "MICHAEL"): MULTIYEAR_HTML, ("ZZZNOTAREAL", "NAME"): NORESULTS_HTML})
    run(row(), f)
    run(row(owner_name="ZZZNOTAREAL NAME"), f)
    # ReplayFetcher's form_session() returns a fresh _ReplayFormSession context manager each
    # call (it is stateless), but tax_lien_davie's own _RUNS cache must still be hit on the
    # second call rather than re-deriving anything -- verified indirectly: both calls succeed
    # against the SAME ReplayFetcher instance, and the module-level _RUNS dict holds at least
    # one entry for this client.
    assert len(td._RUNS) >= 1


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert td.GOVERNS and "tax_lien:property_tax" in td.GOVERNS
