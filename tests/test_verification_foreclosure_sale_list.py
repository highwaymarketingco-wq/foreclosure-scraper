"""foreclosure_sale_list: a firm's sale re-read on the firm's own current list (made-up lists)."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from foreclosure_scraper.verification import registry
from foreclosure_scraper.verification.verifiers import foreclosure_sale_list as F

TODAY = date(2026, 10, 9)


def _li(case, addr, county="Burke", sale="2026-11-04"):
    return {"case_number": case, "street_address": addr, "county": county, "sale_date": sale}


LIST = [_li("26SP000216-110", "8551 Example Drive"), _li("26SP000300-110", "12 Sample St"),
        _li("26SP000301-110", "14 Sample St"), _li("26SP000302-110", "16 Sample St"),
        _li("26SP000303-110", "18 Sample St", sale="2026-12-01")]
TAX = [_li("26CV000871-220", "336 Example Cir", "Cleveland", "2026-10-06"),
       _li("26CV000871-220", "319 Example Cir", "Cleveland", "2026-10-06"),
       _li("26CV000001-220", "1 A St", "Cleveland"), _li("26CV000002-220", "2 A St", "Cleveland"),
       _li("26CV000003-220", "3 A St", "Cleveland")]
# No case_number of its own (the firm's catalog carries parcel ids, not court cases), matching
# the real terry_howe_flc.py Listing shape: some rows have a numbered street_address, some are
# "Off <street>" locator parcels with none -- the same split this file's own applies() already
# handles for every other firm via address-only matching.
FLC = [_li(None, "817 Saxon Ave", "Spartanburg", None), _li(None, "123 Elm St", "Chester", None),
       _li(None, "Off Dodd St", "Spartanburg", None), _li(None, "2 Elm St", "Chester", None),
       _li(None, "4 Elm St", "Chester", None), _li(None, "6 Elm St", "Chester", None)]


@pytest.fixture(autouse=True)
def _lists(monkeypatch):
    F.reset_caches()

    async def nc():
        return LIST

    async def kania():
        return TAX

    async def flc():
        return FLC

    async def broken():
        raise TimeoutError("no answer")

    monkeypatch.setattr(F, "PROVIDERS",
                         {"hutchens_NC": nc, "kania": kania, "shapiro": broken, "terry_howe_flc": flc})
    yield
    F.reset_caches()


def _row(**kw):
    r = {"state": "NC", "county": "Burke", "source": "law_firms.hutchens",
         "listing_type": "foreclosure_sale", "case_number": "26SP000216-110",
         "street_address": "8551 Example Drive", "sale_date": "2026-11-04T00:00:00"}
    r.update(kw)
    return r


def _run(row):
    return asyncio.run(F.verify(row, None, today=TODAY))


def test_registered():
    v = {x.name: x for x in registry.discover()}["foreclosure_sale_list"]
    assert v.identity == "case" and v.ttl_days == 7 and "list_unreadable" in v.transient_reasons
    assert F.applies(_row())
    assert F.applies(_row(source="law_firms.brock_scott"))
    assert not F.applies(_row(source="law_firms.zacchaeus"))       # needs a browser: not read
    assert not F.applies(_row(state="GA"))


def test_listed_is_confirmed():
    r = _run(_row())
    assert r.verdict == "confirmed" and r.evidence["reason"] == "listed"


def test_postponed_shows_its_new_date():
    r = _run(_row(case_number="26SP000303-110", street_address="18 Sample St"))
    assert r.verdict == "confirmed" and r.evidence["reason"] == "listed_new_date"
    assert r.evidence["sale_date_now"] == "2026-12-01"


def test_removed_before_the_sale_is_stale_and_governs_the_sale():
    r = _run(_row(case_number="26SP000999-110"))
    assert r.verdict == "stale" and r.evidence["reason"] == "removed_before_sale"
    assert F.governs_for(r.to_dict()) == ("foreclosure_sale", "upset_bid", "court_sale")


def test_not_listed_after_the_sale_date_is_unconfirmed():
    r = _run(_row(case_number="26SP000999-110", sale_date="2026-10-01"))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "sale_held_or_cancelled"


def test_case_for_another_house_is_refuted():
    r = _run(_row(street_address="77 Other Rd"))
    assert r.verdict == "refuted" and r.evidence["reason"] == "case_address_conflict"


def test_a_multi_parcel_tax_case_matches_the_rows_own_parcel():
    row = _row(source="law_firms.kania", county="Cleveland", case_number="26CV000871-220",
               street_address="319 Example Cir", sale_date="2026-10-06")
    r = _run(row)
    assert r.verdict == "confirmed" and r.evidence["address_relation"] == "match"
    assert F.governs_for(r.to_dict()) == ("tax_sale", "upset_bid")


def test_nc_upset_bids_rows_from_the_kania_page_use_its_list():
    row = _row(source="national.nc_upset_bids", county="Cleveland", case_number="26CV000001-220",
               street_address="1 A St", source_url="https://kanialawfirm.com/tax-foreclosures/x/")
    assert F.applies(row)
    assert _run(row).verdict == "confirmed"


def test_unreadable_list_is_transient():
    r = _run(_row(source="law_firms.shapiro_ingle_powerbi"))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "list_unreadable"
    v = {x.name: x for x in registry.discover()}["foreclosure_sale_list"]
    assert v.is_transient(r.to_dict())


def test_row_with_no_case_matches_by_address_in_the_county():
    r = _run(_row(case_number=None, street_address="12 Sample Street"))
    assert r.verdict == "confirmed" and r.evidence["match_basis"] == "address"


def test_terry_howe_flc_row_with_numbered_address_matches_by_address():
    row = _row(source="counties_sc.terry_howe_flc", county="Spartanburg", case_number=None,
               street_address="817 Saxon Ave", sale_date=None)
    assert F.applies(row)
    r = _run(row)
    assert r.verdict == "confirmed" and r.evidence["match_basis"] == "address"
    assert F.governs_for(r.to_dict()) == ("tax_sale", "upset_bid")


def test_terry_howe_flc_locator_only_row_is_out_of_scope():
    # "Off Dodd St" carries no house number and no case number -- the same scope limit every
    # other firm's address-only matching already has, not a new gap this entry introduces.
    row = _row(source="counties_sc.terry_howe_flc", county="Spartanburg", case_number=None,
               street_address="Off Dodd St", sale_date=None)
    assert not F.applies(row)


def test_terry_howe_flc_ignores_a_foreign_case_number_and_matches_by_address():
    # Live-confirmed 2026-11-20: some real Spartanburg terry_howe_flc board rows carry a
    # "trulia-<id>_ZPID" case_number from cross-source enrichment, never the firm's own (an FLC
    # auction has no court case). Matching that against the firm's case-less catalog must not
    # block the address fallback that would otherwise find the row.
    row = _row(source="counties_sc.terry_howe_flc", county="Spartanburg",
               case_number="trulia-11805212_ZPID", street_address="817 Saxon Ave", sale_date=None)
    assert F.applies(row)
    r = _run(row)
    assert r.verdict == "confirmed" and r.evidence["match_basis"] == "address"


def test_terry_howe_flc_row_for_a_different_county_is_unconfirmed():
    row = _row(source="counties_sc.terry_howe_flc", county="Laurens", case_number=None,
               street_address="817 Saxon Ave", sale_date=None)
    r = _run(row)
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "not_listed_no_date"


def _brock_page(state, start, n, total):
    head = "".join(f"<th>{h}</th>" for h in ("County", "Sale Date", "State", "Court SP #", "Case #",
                                              "Address", "Opening Bid Amt.", "Book Page"))
    rows = "".join(
        f"<tr><td>Burke</td><td><time datetime='2026-11-04'>11/04/2026</time></td><td>{state}</td>"
        f"<td>26SP{i:06d}-110</td><td>26-{i}-FC01</td><td>{i} Sample St  Town, NC 28655</td>"
        f"<td>0.00</td><td></td></tr>" for i in range(start, start + n))
    return (f"<p>Showing {n} of {total} foreclosure sales in {state}</p>"
            f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>")


def _brock(monkeypatch, pages):
    asked = []

    async def get(url):
        asked.append(url)
        v = pages[len(asked) - 1]
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(F, "_plain_get", get)
    monkeypatch.setattr(F, "BROCK_PAUSE_S", 0)
    return asked


def test_brock_reads_every_page_of_one_state(monkeypatch):
    asked = _brock(monkeypatch, [_brock_page("NC", 1, 4, 6), _brock_page("NC", 5, 2, 6)])
    got = asyncio.run(F._brock_scott("NC"))
    assert len(got) == 6 and got[0].case_number == "26SP000001-110"
    assert "_sft_foreclosure_state=nc" in asked[0] and "/page/2/" in asked[1]


@pytest.mark.parametrize("second", [RuntimeError("HTTP 403"), "<html>Forbidden</html>",
                                    _brock_page("VA", 5, 2, 6)])
def test_brock_partial_list_is_never_returned(monkeypatch, second):
    _brock(monkeypatch, [_brock_page("NC", 1, 4, 6), second])
    with pytest.raises(RuntimeError):
        asyncio.run(F._brock_scott("NC"))


def test_brock_blocked_row_is_unconfirmed_not_stale(monkeypatch):
    _brock(monkeypatch, [RuntimeError("HTTP 403")])
    monkeypatch.setattr(F, "PROVIDERS", {})
    r = _run(_row(source="law_firms.brock_scott"))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "list_unreadable"


# ---------------------------------------------------------------- 2026-12-24 fixes

def test_a_slow_list_is_read_once_per_run_even_when_rows_give_up_waiting(monkeypatch):
    """The sweep cancels a row at its deadline. The list read must survive that, be cached, and
    never be started a second time."""
    reads = []

    async def slow():
        reads.append(1)
        await asyncio.sleep(0.15)
        return LIST
    monkeypatch.setattr(F, "PROVIDERS", {"hutchens_NC": slow})
    F.reset_caches()

    async def go():
        out = []
        for _ in range(3):                      # three rows, each cut off by the row deadline
            try:
                await asyncio.wait_for(F.verify(_row(), None, today=TODAY), timeout=0.03)
            except asyncio.TimeoutError:
                out.append("row timed out")
        await asyncio.sleep(0.2)
        out.append((await F.verify(_row(), None, today=TODAY)).verdict)
        return out
    assert asyncio.run(go()) == ["row timed out"] * 3 + ["confirmed"]
    assert len(reads) == 1


def test_a_row_that_waits_out_its_patience_answers_list_loading_which_is_transient(monkeypatch):
    async def slow():
        await asyncio.sleep(0.2)
        return LIST
    monkeypatch.setattr(F, "PROVIDERS", {"hutchens_NC": slow})
    monkeypatch.setattr(F, "LIST_WAIT_S", 0.02)
    F.reset_caches()

    async def go():
        first = await F.verify(_row(), None, today=TODAY)
        await asyncio.sleep(0.25)
        return first, await F.verify(_row(), None, today=TODAY)
    first, later = asyncio.run(go())
    assert first.verdict == "unconfirmed" and first.evidence["reason"] == "list_loading"
    assert "list_loading" in F.TRANSIENT_REASONS and later.verdict == "confirmed"


def test_a_refused_read_is_remembered_and_not_asked_again_this_run(monkeypatch):
    asked = _brock(monkeypatch, [_brock_page("NC", 1, 4, 9), RuntimeError("HTTP 429")] + ["x"] * 9)
    monkeypatch.setattr(F, "PROVIDERS", {})
    F.reset_caches()

    async def go():
        return [await F.verify(_row(source="law_firms.brock_scott"), None, today=TODAY) for _ in range(4)]
    got = asyncio.run(go())
    assert {(r.verdict, r.evidence["reason"]) for r in got} == {("unconfirmed", "list_unreadable")}
    assert len(asked) == 2                                  # page 1, the refused page 2, nothing after


def test_brock_a_row_read_twice_makes_the_list_unreadable_never_a_removed_sale(monkeypatch):
    # 6 sales; one was added while reading, so page 2 repeats sale 4 and sale 6 is never seen,
    # and the row count still reaches the total
    _brock(monkeypatch, [_brock_page("NC", 1, 4, 6), _brock_page("NC", 4, 2, 6)])
    with pytest.raises(RuntimeError, match="read twice"):
        asyncio.run(F._brock_scott("NC"))
    _brock(monkeypatch, [_brock_page("NC", 1, 4, 6), _brock_page("NC", 4, 2, 6)])
    monkeypatch.setattr(F, "PROVIDERS", {})
    F.reset_caches()
    r = _run(_row(source="law_firms.brock_scott", case_number="26SP000006-110",
                  street_address="6 Sample St", sale_date="2027-01-04T00:00:00"))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "list_unreadable"


def test_the_same_case_number_in_another_county_is_not_this_rows_sale(monkeypatch):
    _brock(monkeypatch, [_brock_page("NC", 1, 6, 6)])       # every listing is in Burke
    monkeypatch.setattr(F, "PROVIDERS", {})
    F.reset_caches()
    wake = _row(source="law_firms.brock_scott", county="Wake", case_number="26SP000003-110",
                street_address="3 Sample St", sale_date="2027-01-04T00:00:00")
    r = _run(wake)
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "case_listed_in_another_county"
    F.reset_caches()
    _brock(monkeypatch, [_brock_page("NC", 1, 6, 6)])
    burke = dict(wake, county="Burke County")               # the county's name with its suffix
    assert _run(burke).verdict == "confirmed"
