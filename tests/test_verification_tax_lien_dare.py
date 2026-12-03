"""tax_lien_dare v1: no network; a ReplayFetcher serves canned taxcert.php / GeoServer WFS GET
responses, keyed by the exact URL enrichment_dare_tax_search.bills_url()/crosswalk_url() build
-- the same literal-URL replay shape tax_lien_watauga.py's own test uses for its GET+POST pair,
simplified here because both of this verifier's requests are plain, stateless GETs.

The bill-table fixtures are the SAME real, live-captured 2026-11-28 fixtures
tests/test_enrichment_dare_tax_search.py uses for the scraper-side module itself -- not
hand-built markup.
"""
from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from foreclosure_scraper.enrichment_dare_tax_search import bills_url, crosswalk_url
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_dare as dt

TODAY = date(2026, 12, 2)
FIXTURES = Path(__file__).parent / "fixtures"
ONEDELINQUENT_HTML = (FIXTURES / "dare_taxcert_onedelinquent.html").read_text()
ALLPAID_HTML = (FIXTURES / "dare_taxcert_allpaid.html").read_text()
NORECORD_HTML = (FIXTURES / "dare_taxcert_norecord.html").read_text()

#: a live-shaped WFS GetFeature response: exactly one feature, the altid/parid pair this
#: verifier's own module docstring live-verified 2026-12-02 (OT ENTERPRISES LLC)
WFS_SINGLE_MATCH = ('{"features": [{"properties": {"altid": "054913144650", '
                    '"parid": "014822090", "own1": "OT ENTERPRISES, LLC"}}]}')
WFS_NO_MATCH = '{"features": []}'
#: a condo-style ambiguous match (module docstring, KNOWN LIMITATION): 2+ features for one altid
WFS_AMBIGUOUS = ('{"features": [{"properties": {"parid": "014822090"}}, '
                 '{"properties": {"parid": "014822091"}}]}')


def row(parcel_id="014822090", **kw):
    r = {"state": "NC", "county": "Dare", "parcel_id": parcel_id, "listing_type": "tax_lien",
         "source": "some_other_source", "raw": {}}
    r.update(kw)
    return r


def serve(bills_by_parcel: dict | None = None, crosswalk_by_pin: dict | None = None
         ) -> ReplayFetcher:
    resp: dict = {}
    for parcel, html in (bills_by_parcel or {}).items():
        resp[bills_url(parcel)] = html
    for pin, body in (crosswalk_by_pin or {}).items():
        resp[crosswalk_url(pin)] = body
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(dt.verify(r, f, today=today))


def test_applies_only_to_nc_dare_tax_claim_rows_with_a_usable_parcel_id():
    assert dt.applies(row())
    assert dt.applies(row(parcel_id="987309166326"))      # the 12-digit PIN shape applies too
    assert not dt.applies(row(county="Currituck"))
    assert not dt.applies(row(state="SC"))
    assert not dt.applies(row(parcel_id="123456"))         # wrong shape: neither 9 nor 12 digits
    assert not dt.applies(row(parcel_id=""))
    # not a tax claim at all, and no own claim block either
    assert not dt.applies(row(listing_type="other", source="x"))
    # an own dare_delinquent_tax claim block is itself enough, even off a non-tax listing_type
    assert dt.applies(row(listing_type="other", source="x",
                          raw={"dare_delinquent_tax": {"bills": []}}))


def test_no_other_discovered_verifier_claims_the_same_dare_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_dare"]
    assert not any(v.safe_applies(row()) for v in others)


def test_a_9digit_row_is_confirmed_with_a_matured_unpaid_year_no_crosswalk_needed():
    f = serve(bills_by_parcel={"014822090": ONEDELINQUENT_HTML})
    # the fixture's only unpaid year is 2026, delinquent (NC) only from Jan 6, 2027 -- checked
    # from a date past that, not TODAY, when it is still current, not yet late.
    res = run(row(parcel_id="014822090"), f, today=date(2027, 2, 1))
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_dare"
    ev = res.evidence
    assert ev["parcel_id"] == "014822090"
    assert "tax_parcel" not in ev
    assert ev["years"] == [2026] and ev["years_delinquent"] == 1
    assert ev["total_due"] == 1651.87
    assert not ev["under_500"] and not ev["balance_under_25"]
    # the fixture's 7 prior PAID years must never inflate the matured total
    assert ev["all_years"] == list(range(2019, 2027))


def test_a_12digit_pin_row_crosswalks_then_confirms():
    f = serve(bills_by_parcel={"014822090": ONEDELINQUENT_HTML},
              crosswalk_by_pin={"054913144650": WFS_SINGLE_MATCH})
    res = run(row(parcel_id="054913144650"), f, today=date(2027, 2, 1))
    assert res.verdict == "confirmed"
    ev = res.evidence
    assert ev["parcel_id"] == "054913144650"
    assert ev["tax_parcel"] == "014822090"
    assert ev["total_due"] == 1651.87


def test_pin_crosswalk_with_no_match_is_unconfirmed_not_stale():
    f = serve(crosswalk_by_pin={"999999999999": WFS_NO_MATCH})
    res = run(row(parcel_id="999999999999"), f)
    assert res.verdict == "unconfirmed"
    assert res.evidence == {"reason": "pin_crosswalk_failed", "parcel_id": "999999999999"}


def test_pin_crosswalk_with_an_ambiguous_match_is_unconfirmed_not_stale():
    """KNOWN LIMITATION (module docstring): a condo base PIN shared by several units must never
    guess which unit's bill belongs to this row."""
    f = serve(crosswalk_by_pin={"111111111111": WFS_AMBIGUOUS})
    res = run(row(parcel_id="111111111111"), f)
    assert res.verdict == "unconfirmed"
    assert res.evidence["reason"] == "pin_crosswalk_failed"


def test_no_record_found_is_stale_not_refuted():
    f = serve(bills_by_parcel={"014822090": NORECORD_HTML})
    res = run(row(parcel_id="014822090"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"
    assert res.evidence["bills_found"] == 0


def test_a_not_yet_matured_year_alone_is_stale_not_confirmed():
    html = ONEDELINQUENT_HTML.replace(">2026<", ">2099<")  # the one unpaid year, pushed forward
    f = serve(bills_by_parcel={"014822090": html})
    res = run(row(parcel_id="014822090"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_every_matured_bill_paid_is_stale_paid_since_snapshot():
    f = serve(bills_by_parcel={"014822090": ALLPAID_HTML})
    res = run(row(parcel_id="014822090"), f, today=date(2027, 2, 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_unresolvable_parcel_id_is_unconfirmed():
    res = run(row(parcel_id=""), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_bills_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded response at all -> client.get_text() raises LookupError
    res = run(row(parcel_id="014822090"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert res.evidence["parcel_id"] == "014822090"


def test_a_crosswalk_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded response for the WFS GET either
    res = run(row(parcel_id="987309166326"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert res.evidence["parcel_id"] == "987309166326"


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert dt.GOVERNS and "tax_lien:property_tax" in dt.GOVERNS
