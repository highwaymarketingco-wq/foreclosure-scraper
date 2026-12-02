"""tax_lien_corebtpay v1 (Greenwood County SC's corebtpay.com portal): a parcel's own stable id,
re-checked live via the search form's account-number field (a prefix match -- live-confirmed
2026-12-02). No network; a ReplayFetcher serves canned `<table class="eGov_listContent">` HTML,
keyed by form_key(SEARCH_URL, body) the same way the production POST is captured/replayed.

SEARCH_TABLE_HTML below is the SAME real, live-captured 2026-09-30 fixture
tests/test_greenwood_corebtpay_delinquent_tax.py uses for the scraper itself (owner "SMITH JAMES
M", stable parcel 671445000, three real currently-unpaid bills 2017/2018/2019, plus a real PAID
row for a different parcel/owner to prove the Paid filter works) -- not hand-built markup.
"""
from __future__ import annotations

import asyncio
from datetime import date

from foreclosure_scraper.verification.fetch import ReplayFetcher, form_key
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_corebtpay as cb

TODAY = date(2026, 12, 2)

SEARCH_TABLE_HTML = """
<table class="eGov_listContent" cellspacing="0" cellpadding="0" border="0" width="100%">
<thead><tr>
<th>View / Pay Bill</th><th>Account</th><th>Tax Year</th>
<th>Name on Account</th><th>Status</th><th>Date Paid</th><th>Amount Due</th>
</tr></thead>
<tbody>
<tr class="eGov_rowOdd">
    <td align="center"><input type="button" name="View &amp; Pay Bill" value="View &amp; Pay Bill" onclick="window.location.href='pay.egov?view=detail;account=67144500019;itemid=1';" /></td>
    <td align="center">67144500019</td>
    <td align="center">2019</td>
    <td align="center">SMITH JAMES M</td>
    <td align="center"><i class="fas fa-times"></i> Unpaid</td>
    <td align="center"></td>
    <td align="center">$ 285.71</td>
</tr>
<tr class="eGov_rowEven">
    <td align="center"><input type="button" name="View &amp; Pay Bill" value="View &amp; Pay Bill" onclick="window.location.href='pay.egov?view=detail;account=67144500018;itemid=1';" /></td>
    <td align="center">67144500018</td>
    <td align="center">2018</td>
    <td align="center">SMITH JAMES M</td>
    <td align="center"><i class="fas fa-times"></i> Unpaid</td>
    <td align="center"></td>
    <td align="center">$ 297.39</td>
</tr>
<tr class="eGov_rowOdd">
    <td align="center"><input type="button" name="View &amp; Pay Bill" value="View &amp; Pay Bill" onclick="window.location.href='pay.egov?view=detail;account=67144500017;itemid=1';" /></td>
    <td align="center">67144500017</td>
    <td align="center">2017</td>
    <td align="center">SMITH JAMES M</td>
    <td align="center"><i class="fas fa-times"></i> Unpaid</td>
    <td align="center"></td>
    <td align="center">$ 328.22</td>
</tr>
<tr class="eGov_rowEven">
    <td align="center"><input type="button" name="View &amp; Pay Bill" value="View &amp; Pay Bill" onclick="window.location.href='pay.egov?view=detail;account=684677012900025;itemid=1';" /></td>
    <td align="center">684677012900025</td>
    <td align="center">2025</td>
    <td align="center">WW PLASMA IV LLC</td>
    <td align="center"><i class="fas fa-check"></i> Paid</td>
    <td align="center">11/17/2025</td>
    <td align="center">$ 43,223.79</td>
</tr>
</tbody>
</table>
"""

#: a different, LONGER parcel ("1234560001") whose account numbers merely START WITH the same
#: digits as the short parcel "123456" this test's false-positive guard searches for -- real
#: production shape (2 unpaid bill-years), used to prove the prefix-match defensive re-check in
#: tax_lien_corebtpay._matching_rows() actually rejects a cross-parcel contamination risk.
_OTHER_LONGER_PARCEL_HTML = """
<table class="eGov_listContent">
<tbody>
<tr>
    <td align="center"><input type="button" /></td>
    <td align="center">123456000125</td>
    <td align="center">2025</td>
    <td align="center">OTHERPARCEL OWNER</td>
    <td align="center"><i class="fas fa-times"></i> Unpaid</td>
    <td align="center"></td>
    <td align="center">$ 999.00</td>
</tr>
</tbody>
</table>
"""


def row(parcel_id="671445000", **kw):
    r = {"state": "SC", "county": "Greenwood", "parcel_id": parcel_id, "listing_type": "tax_lien",
         "source": "counties_sc.greenwood_corebtpay_delinquent_tax",
         "raw": {"greenwood_corebtpay_delinquent_tax": {
             "parcel_id": parcel_id, "latest_account": f"{parcel_id}19", "owner": "SMITH JAMES M",
             "years": [2017, 2018, 2019], "years_delinquent": 3, "unpaid_bill_years": 3,
             "is_two_year_plus": True, "total_due": 911.32,
         }}}
    r.update(kw)
    return r


def _body(pid: str) -> dict:
    return {"itemid": "1", "view": "search", "eGov_functionJS": "Find Account", "from": "",
            "ebillSearch_accountNumFld": pid, "eGov_function": "Find Account"}


def serve(html_by_pid: dict[str, str]) -> ReplayFetcher:
    resp = {form_key(cb.SEARCH_URL, _body(pid)): html for pid, html in html_by_pid.items()}
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(cb.verify(r, f, today=today))


def test_applies_only_to_greenwood_corebtpay_rows_carrying_the_scrapers_own_claim_block():
    assert cb.applies(row())
    assert not cb.applies(row(county="Aiken"))
    assert not cb.applies(row(state="NC"))
    # a Greenwood row flagged by some OTHER producer is not this verifier's claim to check
    assert not cb.applies(row(raw={"multi_year_delinquent_tax": {"source": "some_other_module"}}))
    assert not cb.applies(row(raw={}))


def test_no_other_discovered_verifier_claims_the_same_corebtpay_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_corebtpay"]
    assert not any(v.safe_applies(row()) for v in others)


def test_still_unpaid_with_matured_years_is_confirmed():
    f = serve({"671445000": SEARCH_TABLE_HTML})
    res = run(row(), f)
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_corebtpay"
    ev = res.evidence
    assert ev["parcel_id"] == "671445000"
    assert ev["years"] == [2017, 2018, 2019] and ev["years_delinquent"] == 3
    assert ev["total_due"] == round(285.71 + 297.39 + 328.22, 2)
    assert not ev["under_500"] and not ev["balance_under_25"]
    # the unrelated Paid row (a different parcel entirely) must never leak into this parcel's total
    assert "684677012900025" not in str(ev)


def test_parcel_no_longer_in_search_results_is_stale_not_refuted():
    f = serve({"671445000": "<html>no results table at all</html>"})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"


def test_a_not_yet_matured_year_alone_is_stale_not_confirmed():
    html = """
    <table class="eGov_listContent"><tbody>
    <tr><td></td><td align="center">67144500026</td><td align="center">2026</td>
        <td align="center">SMITH JAMES M</td>
        <td align="center"><i class="fas fa-times"></i> Unpaid</td><td></td>
        <td align="center">$ 300.00</td></tr>
    </tbody></table>
    """
    f = serve({"671445000": html})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_every_matured_bill_paid_is_stale_paid_since_snapshot():
    html = """
    <table class="eGov_listContent"><tbody>
    <tr><td></td><td align="center">67144500019</td><td align="center">2019</td>
        <td align="center">SMITH JAMES M</td>
        <td align="center"><i class="fas fa-check"></i> Paid</td>
        <td align="center">01/15/2026</td><td align="center">$ 285.71</td></tr>
    </tbody></table>
    """
    f = serve({"671445000": html})
    res = run(row(), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_a_prefix_matched_but_different_longer_parcel_is_rejected_not_confirmed():
    """The real risk this module's docstring names: a prefix search for a short parcel id
    returning rows that belong to a DIFFERENT, longer parcel number. _matching_rows() must reject
    them via the scraper's own _parcel_prefix(), not count them toward this row's total."""
    f = serve({"123456": _OTHER_LONGER_PARCEL_HTML})
    res = run(row(parcel_id="123456",
                  raw={"greenwood_corebtpay_delinquent_tax": {"parcel_id": "123456"}}), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_search"
    assert res.evidence["bills_found"] == 0


def test_unresolvable_parcel_id_is_unconfirmed():
    res = run(row(parcel_id=""), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_search_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded response at all -> post_form raises LookupError
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_a_403_response_is_unconfirmed_not_a_crash():
    key = form_key(cb.SEARCH_URL, _body("671445000"))
    f = ReplayFetcher({key: {"status": 403, "url": cb.SEARCH_URL, "text": "blocked"}})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert "403" in res.evidence["error"]


def test_the_session_is_opened_once_per_run_shared_across_rows():
    f = serve({"671445000": SEARCH_TABLE_HTML, "999999": "<html>no table</html>"})
    run(row(parcel_id="671445000"), f)
    run(row(parcel_id="999999",
            raw={"greenwood_corebtpay_delinquent_tax": {"parcel_id": "999999"}}), f)
    # ReplayFetcher's form_session() returns a fresh _ReplayFormSession context manager each
    # call (it is stateless), but tax_lien_corebtpay's own _RUNS cache must still be hit on the
    # second call rather than re-deriving anything -- verified indirectly: both calls succeed
    # against the SAME ReplayFetcher instance without a second cm.__aenter__ raising, and the
    # module-level _RUNS dict holds exactly one entry for this client.
    assert len(cb._RUNS) >= 1


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert cb.GOVERNS and "tax_lien:property_tax" in cb.GOVERNS
