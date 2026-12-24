"""tax_lien_ptscloud: a published tax list's row (owner, year, advertised principal; no parcel, no
bill number) is looked up by owner and counts only with the owner AND the advertised amount on a
bill of that year. Made-up names and numbers, the live answer's shape (2026-12-24). No network."""
import asyncio
import json
from datetime import date
from urllib.parse import quote

from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.verifiers import tax_lien_ptscloud as p

TODAY = date(2026, 12, 24)


def url(q):
    return p.SEARCH_URL.format(q=quote(q, safe=""), tenant="Hyde")


def bill(parcel, year, orig, due, owner, status=None, n="1"):
    return {"id": f"{parcel}{year}{n}", "billNumber": f"00000{parcel}-{year}-{year}-0000-00", "taxYear": str(year),
            "parcelId": parcel, "billParentType": "Real Property", "billType": "Real",
            "billStatus": status or ("UNPAID" if due else "PAID"), "originalBillAmount": orig, "amountDue": due,
            "flags": [], "ownerName1": owner, "ownerName2": None, "additionalOwners": [],
            "propertyAddress1": "0 DEFAULT STREET"}


def row(owner="MARSH, DELIA QUINCE", amount=1001.93, year=2025, **kw):
    r = {"state": "NC", "county": "Hyde", "source": "counties_nc.albemarle_observer_tax_lists",
         "listing_type": "tax_lien", "owner_name": owner, "parcel_id": None, "street_address": None,
         "raw": {"albemarle_observer_tax_list": {"county": "Hyde", "list_year": year, "owner": owner,
                                                 "total_due": amount, "bills": [{"year": None, "amount": amount}],
                                                 "principal_only": True}}}
    r.update(kw)
    return r


MINE = [bill("4030", 2026, 1040.10, 1040.10, "MARSH, DELIA QUINCE"), bill("4030", 2025, 1001.93, 705.5, "MARSH, DELIA QUINCE"),
        bill("4030", 2024, 821.93, 0, "MARSH, DELIA QUINCE")]
OTHER = [bill("4029", 2025, 92, 0, "MARSH, DELIA QUINCE"), bill("14908", 2025, 1001.93, 1001.93, "MARSH, ARTHUR")]


def served(owner_results, parcel="4030", parcel_results=None, total=None):
    body = {"totalCount": total if total is not None else len(owner_results), "results": owner_results}
    pages = {url("MARSH DELIA"): json.dumps(body)}
    if parcel_results is not None:
        pages[url(parcel)] = json.dumps({"totalCount": len(parcel_results), "results": parcel_results})
    return ReplayFetcher(pages)


def run(r, f):
    return asyncio.run(p.verify(r, f, today=TODAY))


def test_owner_and_amount_find_the_parcel_and_it_is_confirmed():
    res = run(row(), served(MINE + OTHER, parcel_results=MINE))
    assert res.verdict == "confirmed", res.evidence
    ev = res.evidence
    assert ev["tax_parcel"] == "4030" and ev["tax_parcel_from"] == "owner_and_advertised_amount"
    assert ev["advertised_matches"] == 1 and ev["tax_parcel_row_own"] is True
    assert ev["delinquent_by_year"] == {"2025": 705.5}
    assert "MARSH" not in json.dumps(ev)


def test_a_namesake_with_the_same_amount_does_not_count():
    res = run(row(), served([bill("14908", 2025, 1001.93, 1001.93, "MARSH, ARTHUR")]))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_no_match"


def test_the_owner_with_another_amount_does_not_count():
    res = run(row(amount=555.55), served(MINE + OTHER))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_no_match"


def test_the_amount_on_another_year_does_not_count():
    res = run(row(year=2023), served(MINE))
    assert res.evidence["reason"] == "owner_lookup_no_match"


def test_two_parcels_of_the_owner_with_that_amount_are_ambiguous():
    res = run(row(), served(MINE + [bill("7777", 2025, 1001.93, 1001.93, "MARSH, DELIA QUINCE")]))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_ambiguous"
    assert res.evidence["advertised_matches"] == 2


def paged(pages, parcel_results=None, parcel="4030"):
    out = {}
    for i, res in enumerate(pages):
        out[url("MARSH DELIA").replace("pageIndex=0&", f"pageIndex={i}&")] = json.dumps({"totalCount": 999, "results": res})
    if parcel_results is not None:
        out[url(parcel)] = json.dumps({"totalCount": len(parcel_results), "results": parcel_results})
    return ReplayFetcher(out)


def filler(n, start=50000):
    return [bill(str(start + i), 2019, 10.0 + i, 0, "MARSH, OTHER PERSON") for i in range(n)]


def test_a_full_page_reads_the_following_pages():
    # the hit is on the second page; the third is short, so the answer is complete
    f = paged([filler(100), filler(97, 60000) + MINE, filler(5, 70000)][:2] + [[]], parcel_results=MINE)
    res = run(row(), f)
    assert res.verdict == "confirmed" and res.evidence["tax_parcel"] == "4030" and res.evidence["advertised_pages"] == 3
    assert len(set(f.asked)) == 4
    # a second parcel with the owner's amount on a later page makes it ambiguous, not confirmed
    twin = [bill("7777", 2025, 1001.93, 1001.93, "MARSH, DELIA QUINCE")]
    res = run(row(), paged([(MINE + filler(100))[:100], twin + filler(3)], parcel_results=MINE))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_ambiguous"


def test_still_full_after_the_last_page_is_cut_off_with_or_without_a_hit():
    pages = [(MINE + filler(100, 1000 * (i + 1)))[:100] for i in range(p.OWNER_SEARCH_MAX_PAGES)]
    f = paged(pages, parcel_results=MINE)
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_truncated"
    assert len(set(f.asked)) == p.OWNER_SEARCH_MAX_PAGES


def test_a_total_above_a_short_page_is_not_a_cut_off_answer():
    # the county's totalCount runs a few above what it returns while the next page is empty
    res = run(row(), served(MINE + OTHER, total=len(MINE + OTHER) + 4, parcel_results=MINE))
    assert res.verdict == "confirmed" and res.evidence["tax_parcel"] == "4030"
    assert run(row(amount=555.55), served(MINE, total=9)).evidence["reason"] == "owner_lookup_no_match"


def test_a_relative_or_a_junior_with_the_same_amount_does_not_count():
    for other in ("MARSH, DELIA ANN", "MARSH, DELIA QUINCE JR", "MARSH, QUINCE"):
        f = served([bill("9999", 2025, 1001.93, 0, other)], parcel="9999", parcel_results=[bill("9999", 2025, 1001.93, 0, other)])
        res = run(row(), f)
        assert res.verdict == "unconfirmed" and res.evidence["reason"] == "owner_lookup_no_match", other


def test_another_countys_list_block_is_not_looked_up_here():
    r = row(); r["raw"]["albemarle_observer_tax_list"]["county"] = "Washington"
    assert run(r, ReplayFetcher({})).evidence["reason"] == "parcel_unresolvable"


def test_two_requests_at_most_and_failures_do_not_poison_later_rows():
    f = served(MINE + OTHER, parcel_results=MINE)
    assert run(row(), f).verdict == "confirmed"
    assert len(set(f.asked)) == 2
    dead = ReplayFetcher({})
    for _ in range(3):
        res = run(row(), dead)
        assert res.evidence["reason"] == "fetch_failed" and "MARSH" not in json.dumps(res.evidence)
    other = {"state": "NC", "county": "Hyde", "source": "x", "listing_type": "tax_lien", "owner_name": "Z", "parcel_id": "4030", "raw": {}}
    res = asyncio.run(p.verify(other, dead, today=TODAY))
    assert "MARSH" not in json.dumps(res.evidence) and res.evidence["reason"] != "tenant_unhealthy"


def test_a_row_of_another_source_without_a_parcel_is_still_unresolvable():
    r = row(source="counties_nc.some_other_list")
    res = run(r, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_failed_search_never_puts_the_name_in_the_evidence():
    res = run(row(), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert "MARSH" not in json.dumps(res.evidence) and "url" not in res.evidence


def test_owner_query():
    assert p.owner_query("ABRAMS, SHELIA MCCULLOUGH") == "ABRAMS SHELIA"
    assert p.owner_query("SPENCER FARMS, LLC") == "SPENCER FARMS"
    assert p.owner_query("ESTATE OF JOHN MARSH") == "JOHN MARSH"
    assert p.owner_query("O'NEAL, MARY") == "O'NEAL MARY"
