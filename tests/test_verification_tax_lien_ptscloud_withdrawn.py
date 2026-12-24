"""tax_lien_ptscloud: a withdrawn roll row is asked by the roll parcel number it kept (owner
decision 2026-12-24). The number came from a description, so `confirmed` needs the county's owner
to be the row's owner. Synthetic owners, streets and numbers; the shape of the real answers."""
from __future__ import annotations

import asyncio
import json
from datetime import date
from urllib.parse import quote

from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.verifiers import tax_lien_ptscloud as p

TODAY = date(2026, 12, 24)


def bill(parcel, year, due, status, owner, addr="12 TEST RIDGE RD"):
    return {"id": f"{parcel}{year}", "billNumber": f"{parcel}-{year}", "taxYear": str(year),
            "parcelId": parcel, "billParentType": "Real Property", "billType": "REG",
            "billStatus": status, "originalBillAmount": due, "amountDue": due if status == "UNPAID" else 0,
            "flags": [], "propertyAddress1": addr, "ownerName1": owner, "ownerName2": None,
            "additionalOwners": []}


def search(query, results, tenant="Madison"):
    url = p.SEARCH_URL.format(q=quote(query, safe=""), tenant=quote(tenant))
    return url, json.dumps({"totalCount": len(results), "filteredCount": len(results), "results": results})


def run(row, *pairs):
    return asyncio.run(p.verify(row, ReplayFetcher(dict(pairs)), today=TODAY))


def withdrawn(owner="TESTOWNER ALPHA", **kw):
    row = {"source": p.ROLL_SLUG, "state": "NC", "county": "Madison", "listing_type": "unknown",
           "parcel_id": None, "street_address": None, "owner_name": owner,
           "raw": {"tax_claim_withdrawn": {"reason": "nothing but the type", "listing_type": "tax_lien",
                                           "roll_parcel_in_description": "55501"}}}
    row.update(kw)
    return row


def test_a_withdrawn_roll_row_applies_and_is_asked_by_its_kept_number():
    row = withdrawn()
    assert p.applies(row) and p.withdrawn_roll_parcel(row) == "55501"
    assert p.parcel_candidates(row, "Madison", None)[0] == ("55501", "withdrawn_roll_parcel")
    own, exact = p.row_parcel_ids(row, "Madison", None)
    assert "55501" in own and "55501" not in exact           # from a description: never exact


def test_delinquent_bill_with_the_same_owner_confirms():
    r = run(withdrawn(), search("55501", [bill("55501", 2024, 310.5, "UNPAID", "TESTOWNER ALPHA"),
                                          bill("55501", 2023, 290.0, "UNPAID", "TESTOWNER ALPHA")]))
    assert r.verdict == "confirmed"
    assert r.evidence["tax_parcel_from"] == "withdrawn_roll_parcel" and r.evidence["owner_match"] == "same"
    assert "owner_corroborated_by" not in r.evidence


def test_a_different_owner_does_not_confirm():
    r = run(withdrawn(), search("55501", [bill("55501", 2024, 310.5, "UNPAID", "ZZOTHER OMEGA LLC")]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "bill_owner_differs"
    r = run(withdrawn(), search("55501", [bill("55501", 2024, 310.5, "UNPAID", "TESTOWNER OMEGA LLC")]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "bill_owner_partial"   # a shared word is not the owner


def test_no_owner_on_either_side_does_not_confirm():
    r = run(withdrawn(), search("55501", [bill("55501", 2024, 310.5, "UNPAID", None)]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "withdrawn_parcel_owner_not_same"
    r = run(withdrawn(owner=None), search("55501", [bill("55501", 2024, 310.5, "UNPAID", "TESTOWNER ALPHA")]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "withdrawn_parcel_owner_not_same"


def test_another_parcels_bills_in_the_answer_are_not_read():
    r = run(withdrawn(), search("55501", [bill("955501", 2024, 310.5, "UNPAID", "TESTOWNER ALPHA")]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "parcel_not_found"


def detail(bill_id, paid_on, tenant="Madison", begin="2026-01-07"):
    url = p.DETAIL_URL.format(bill_id=quote(bill_id), tenant=quote(tenant))
    return url, json.dumps({"statusType": "PAID", "interestBeginDate": f"{begin}T00:00:00",
                            "lastPaymentDate": f"{paid_on}T00:00:00", "interestPaid": 0,
                            "transactions": [{"transactionType": "PAYMENT",
                                              "transactionCreationDate": f"{paid_on}T10:00:00"}]})


def test_paid_answers_stand_only_for_the_same_owner():
    """stale / refuted need no address on a row that has none, so the owner must decide here too."""
    for paid_on, verdict in (("2026-03-02", "stale"), ("2025-11-20", "refuted")):
        for owner, want in (("TESTOWNER ALPHA", verdict), ("ZZOTHER OMEGA LLC", "unconfirmed"), (None, "unconfirmed")):
            r = run(withdrawn(), search("55501", [bill("55501", 2025, 0, "PAID", owner)]),
                    detail("555012025", paid_on))
            assert r.verdict == want, (paid_on, owner, r.verdict, r.evidence.get("reason"))
            if want == "unconfirmed":
                assert r.evidence["reason"] == "withdrawn_parcel_owner_not_same" and r.evidence["note"] == f"was {verdict}"


def test_an_answer_from_any_other_parcel_never_decides_a_withdrawn_row():
    # the kept number finds nothing, the board parcel does, and its number is exact: still not decisive
    row = withdrawn(parcel_id="700001")
    r = run(row, search("55501", []), search("700001", [bill("700001", 2024, 310.5, "UNPAID", "ZZOTHER OMEGA LLC")]))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "withdrawn_row_not_read_on_its_roll_parcel"
    r = run(row, search("55501", []), search("700001", [bill("700001", 2024, 310.5, "UNPAID", "TESTOWNER ALPHA")]))
    assert r.verdict == "unconfirmed"
    # the gate reads the row, so an evidence origin rewritten by an address follow cannot slip past it
    from foreclosure_scraper.verification.core import result
    followed = result(p.SIGNAL, "confirmed", {"tax_parcel_from": "address_search", "followed_from_parcel": "55501",
                                              "owner_match": "same"}, source=p.SOURCE, version=p.VERSION)
    assert p.withdrawn_gate(withdrawn(street_address="12 TEST RIDGE RD"), followed).verdict == "unconfirmed"
    assert p.withdrawn_gate({"source": "counties_nc.x_tax", "raw": {}}, followed).verdict == "confirmed"   # other rows untouched


def test_only_the_rolls_own_row_and_only_without_a_roll_block():
    other = withdrawn(source="counties_generic.state_contamination.nc_ust_incidents")
    assert p.withdrawn_roll_parcel(other) is None and not p.applies(other)
    back = withdrawn()
    back["raw"][p.ROLL_KEY] = {"tenant": "Madison", "parcel_raw": "777", "parcel": "777"}
    assert p.withdrawn_roll_parcel(back) is None
    assert p.parcel_candidates(back, "Madison", back["raw"][p.ROLL_KEY])[0] == ("777", "roll_block")
    assert not p.applies(withdrawn(county="Buncombe")) and not p.applies(withdrawn(county="Wake"))
    assert p.withdrawn_roll_parcel(withdrawn(raw={"tax_claim_withdrawn": {"roll_parcel_in_description": "0000"}})) is None


def test_a_restored_row_keeps_being_asked_by_the_same_number_and_rule():
    row = withdrawn(listing_type="tax_lien",
                    raw={"tax_claim_restored": {"at": "2026-12-24", "roll_parcel": "55501"}})
    assert p.withdrawn_roll_parcel(row) == "55501"
    r = run(row, search("55501", [bill("55501", 2024, 310.5, "UNPAID", "TESTOWNER OMEGA LLC")]))
    assert r.verdict == "unconfirmed"                          # still not exact: the owner decides
