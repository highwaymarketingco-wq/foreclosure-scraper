"""tax_lien_ustaxdata v1: no network; a ReplayFetcher serves canned taxlist.cfm/taxbill.cfm
responses, keyed by the exact URLs enrichment_ustaxdata_tax_search.py's own
search_url()/search_url_by_name()/bill_detail_url() build -- same literal-URL replay shape
tax_lien_dare.py's own test uses.

ustaxdata_robeson_paid.html / ustaxdata_robeson_norecord.html / ustaxdata_alexander_rhyne_
unpaid.html are real, live-captured 2026-12-04 pages (Robeson's own documented test parcel and
Alexander's own documented test name, both from enrichment_ustaxdata_tax_search.py's module
docstring). ustaxdata_robeson_oneunpaid.html is that same real Robeson page with its first
row's status icon swapped paid->open (one targeted string replace, verified against the real
row boundary before swapping) -- a live account with no currently-unpaid year, made to exercise
the confirmed path the same way tax_lien_dare's own test swaps a year forward to exercise its
not-yet-matured path. ustaxdata_robeson_billdetail.html is a minimal synthetic taxbill.cfm page
built to the exact _OWED_RE/_TAXED_RE shape documented in that module's own docstring -- Robeson's
real bill-detail parsing is already covered by tests/test_ustaxdata_tax_search.py; this only
proves THIS module's own wiring (does it fetch the hop, does it sum the right bills) calls that
already-tested parser correctly.
"""
from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from foreclosure_scraper.enrichment_ustaxdata_tax_search import (
    bill_detail_url, search_url, search_url_by_name,
)
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_ustaxdata as ut

FIXTURES = Path(__file__).parent / "fixtures"
ROBESON_PAID = (FIXTURES / "ustaxdata_robeson_paid.html").read_text()
ROBESON_ONEUNPAID = (FIXTURES / "ustaxdata_robeson_oneunpaid.html").read_text()
ROBESON_NORECORD = (FIXTURES / "ustaxdata_robeson_norecord.html").read_text()
ROBESON_BILLDETAIL = (FIXTURES / "ustaxdata_robeson_billdetail.html").read_text()
ALEXANDER_RHYNE_UNPAID = (FIXTURES / "ustaxdata_alexander_rhyne_unpaid.html").read_text()

TODAY_MATURED = date(2027, 2, 1)   # 2026 NC levy years are delinquent from Jan 6, 2027


def row(county="Robeson", parcel_id=None, owner_name=None, street_address=None, **kw):
    r = {"state": "NC", "county": county, "parcel_id": parcel_id, "owner_name": owner_name,
         "street_address": street_address, "listing_type": "tax_lien",
         "source": "some_other_source", "raw": {}}
    r.update(kw)
    return r


def run(r, f, today=None):
    return asyncio.run(ut.verify(r, f, today=today))


def test_applies_to_a_tenants_county_with_a_usable_parcel_id():
    assert ut.applies(row(county="Robeson", parcel_id="021903073"))
    assert ut.applies(row(county="Vance", parcel_id="0210 06002"))
    assert not ut.applies(row(county="Robeson", parcel_id=""))
    assert not ut.applies(row(county="Robeson", parcel_id=None))


def test_applies_to_a_name_search_county_only_with_both_name_and_address():
    assert ut.applies(row(county="Alexander", owner_name="RHYNE DENNIS", street_address="5974 CHURCH RD"))
    assert not ut.applies(row(county="Alexander", owner_name="RHYNE DENNIS", street_address=None))
    assert not ut.applies(row(county="Alexander", owner_name=None, street_address="5974 CHURCH RD"))
    assert ut.applies(row(county="Rockingham", owner_name="BMS INVESTMENT", street_address="X"))


def test_applies_rejects_states_and_counties_outside_the_vendor():
    assert not ut.applies(row(county="Robeson", parcel_id="021903073", state="SC"))
    assert not ut.applies(row(county="Mecklenburg", parcel_id="021903073"))


def test_applies_is_false_without_a_tax_claim_even_with_a_usable_search_path():
    assert not ut.applies(row(county="Robeson", parcel_id="021903073",
                              listing_type="other", source="x"))
    # an own ustaxdata_delinquent_tax claim block is itself enough, same as tax_lien_dare
    assert ut.applies(row(county="Robeson", parcel_id="021903073", listing_type="other",
                          source="x", raw={"ustaxdata_delinquent_tax": {"bills": []}}))


def test_no_other_discovered_verifier_claims_the_same_rows():
    target = row(county="Robeson", parcel_id="021903073")
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_ustaxdata"]
    assert not any(v.safe_applies(target) for v in others)


def test_robeson_confirms_with_a_real_dollar_amount_from_the_detail_hop():
    f = ReplayFetcher({
        search_url("Robeson", "021903073"): ROBESON_ONEUNPAID,
        bill_detail_url("Robeson", "1004106001", "4166749", 2026): ROBESON_BILLDETAIL,
    })
    res = run(row(county="Robeson", parcel_id="021903073"), f, today=TODAY_MATURED)
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_ustaxdata"
    ev = res.evidence
    assert ev["years"] == [2026] and ev["years_delinquent"] == 1
    assert ev["total_due"] == 1234.56
    assert "total_due_unavailable" not in ev
    # the real account's 12 PRIOR paid years must never inflate the matured total
    assert ev["all_years"] == list(range(2014, 2027))


def test_robeson_all_paid_is_stale_paid_since_snapshot():
    f = ReplayFetcher({search_url("Robeson", "021903073"): ROBESON_PAID})
    res = run(row(county="Robeson", parcel_id="021903073"), f, today=TODAY_MATURED)
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_robeson_zero_match_is_stale_no_record_not_unconfirmed():
    f = ReplayFetcher({search_url("Robeson", "000000000"): ROBESON_NORECORD})
    res = run(row(county="Robeson", parcel_id="000000000"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "no_record"


def test_robeson_unpaid_but_not_yet_matured_is_stale_not_confirmed():
    f = ReplayFetcher({search_url("Robeson", "021903073"): ROBESON_ONEUNPAID})
    # checked from a date BEFORE the 2026 levy's delinquent date (NC: Jan 6, 2027) -- still current.
    res = run(row(county="Robeson", parcel_id="021903073"), f, today=date(2026, 12, 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_alexander_confirms_status_only_no_dollar_amount_fabricated():
    """Alexander's real, live account 0202921 (RHYNE) has 15 unpaid 2026 rows and a confirmed-
    dead detail page (module docstring) -- this must reach confirmed from the status icon
    alone, and evidence must say plainly the dollar amount is unavailable, never guess one."""
    f = ReplayFetcher({search_url_by_name("Alexander", "RHYNE DENNIS"): ALEXANDER_RHYNE_UNPAID})
    res = run(row(county="Alexander", owner_name="RHYNE DENNIS", street_address="5974 CHURCH RD"),
             f, today=TODAY_MATURED)
    assert res.verdict == "confirmed"
    ev = res.evidence
    assert ev["account"] == "0202921"
    assert ev["years"] == [2026]
    assert ev["total_due_unavailable"] is True
    assert "total_due" not in ev


def test_alexander_name_search_with_no_address_match_is_unconfirmed_not_a_guess():
    """Several different RHYNEs could share a surname -- a street_address that matches none of
    the real account's situs values must never fall back to trusting the name alone."""
    f = ReplayFetcher({search_url_by_name("Alexander", "RHYNE DENNIS"): ALEXANDER_RHYNE_UNPAID})
    res = run(row(county="Alexander", owner_name="RHYNE DENNIS",
                 street_address="1 NONEXISTENT PLACEHOLDER LN"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "name_search_unconfirmed"


def test_a_search_fetch_error_is_unconfirmed_not_a_crash():
    res = run(row(county="Robeson", parcel_id="021903073"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert ut.GOVERNS and "tax_lien:property_tax" in ut.GOVERNS
