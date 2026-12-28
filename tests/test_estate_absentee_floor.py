"""Owner decision 2026-12-28: an estate property whose owner's mail goes elsewhere is WARM,
labelled "death not verified", only with solid proof (county heir roll, a probate or estate case or
notice, or "heirs" / "estate of" / "deceased" in the owner name)."""
from datetime import date

import pytest

from foreclosure_scraper import board_dedupe_stream as B
from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 28)
AWAY = {"mailing": "99 OTHER RD ELSEWHERE NC 28000", "absentee": True}
OUT = {"mailing": "99 OTHER RD ELSEWHERE GA 30000", "absentee": True, "out_of_state": True}
HOME = {"mailing": "12 TEST ST TESTTOWN NC 28801", "absentee": False}
ROLL = "counties_nc.nc_tax_roll_test"


def row(owner="TESTOWNER ALPHA", *, mail=AWAY, street="12 TEST ST", parcel="237", source=ROLL,
        listing_type="distressed", **raw):
    r = {"owner_mailing": dict(mail)} if mail else {}
    r.update(raw)
    return Listing(source=source, source_url="https://example.test/", listing_type=listing_type, state="NC",
                   county="Testcounty", city="Testtown", zip_code="28801", owner_name=owner,
                   street_address=street, parcel_id=parcel, raw=r)


def stack(*rows):
    D.score_board(list(rows), today=TODAY, leave_scored_sources=())
    return rows[0].raw["distress_stack"]


def floored(ds):
    return (ds["tier"] == "WARM" and ds.get("tier_floor") == "estate_absentee"
            and D.LABEL_DEATH_NOT_VERIFIED in ds["labels"])


def not_floored(ds):
    return (ds.get("tier_floor") != "estate_absentee"
            and D.LABEL_DEATH_NOT_VERIFIED not in (ds.get("labels") or []))


@pytest.mark.parametrize("li,kind", [
    (row(heir_estate={"owner_of_record": "X", "match": "heirs"}), "county_heir_roll"),
    (row("TESTOWNER HEIRS"), "owner_name"),
    (row("TESTOWNER ALPHA (HRS)"), "owner_name"),
    (row("ESTATE OF ALPHA TESTOWNER"), "owner_name"),
    (row("ALPHA TESTOWNER DECEASED"), "owner_name"),
])
def test_roll_or_name_proof_and_mail_elsewhere_is_floored_to_warm(li, kind):
    ds = stack(li)
    assert floored(ds), ds
    assert ds["estate_proof"] == [kind]


CASES = [
    dict(probate={"decedent": "Alpha Testowner", "es_case_number": "2026ES0000001"}),
    dict(source="counties_sc.horry_probate", listing_type="probate_notice"),
    dict(also_seen_in=[{"source": "counties_nc.nc_ecourts_estates", "listing_type": "probate_notice"}]),
]


@pytest.mark.parametrize("kw", CASES)
def test_a_case_is_proof_and_the_row_is_warm(kw):
    # already WARM by the base rule (a case signal beside absentee): no floor, no label needed
    ds = stack(row(**kw))
    assert ds["estate_proof"] == ["probate_case"] and ds["tier"] == "WARM" and not_floored(ds), ds


@pytest.mark.parametrize("kw", CASES)
def test_a_case_row_cold_by_the_base_rule_is_floored(kw):
    ds = stack(row(street="0 TEST ST", mail=OUT, **kw))
    assert ds["tier"] == "WARM" and ds["estate_proof"] == ["probate_case"], ds


@pytest.mark.parametrize("li", [
    row(),
    row("TESTOWNER ALPHA LIFE ESTATE", life_events=["life_estate"]),
    row("LIFE ESTATE OF ALPHA TESTOWNER"),
    row(heir_estate={"owner_of_record": "X", "match": "life_estate", "life_estate": True}),
    row("TESTOWNER ALPHA ET AL"),
    row("TESTOWNER ALPHA ET UX"),
    row("TESTOWNER ALPHA ESTATE"),
    row("REAL ESTATE OF TESTVILLE LLC"),
    row(life_events=["estate_probate", "multiple_heirs"]),
    row(relationship_signal={"kind": "probate", "keyword": "DEED OF DISTRIBUTION"}),
    row(source="counties_sc.sc_rod_cott", listing_type="probate_notice"),
    row(source="public_notices.gannett_obituaries", listing_type="probate_notice"),
    row(source="national.estate_sales", listing_type="estate_lead"),
    row(source="counties_sc.sc_probate_net", listing_type="probate_notice",
        sc_probate_net={"record_kind": "marriage"}),
    # reached the property by a name search only
    row(probate={"decedent": "Alpha Testowner", "case_number": "1", "case_count": 2}),
    row(source="counties_sc.horry_probate", listing_type="probate_notice",
        resolved_from_name={"confidence": "unique_match"}),
])
def test_excluded_evidence_is_not_proof(li):
    ds = stack(li)
    assert "estate_proof" not in ds and not_floored(ds), ds


def test_mail_to_the_property_or_no_mailing_is_not_floored():
    for li in (row("TESTOWNER HEIRS", mail=HOME), row("TESTOWNER HEIRS", mail=None)):
        assert not_floored(stack(li))


def test_out_of_state_counts_without_a_house_number():
    ds = stack(row("TESTOWNER HEIRS", street="0 TEST ST", mail=OUT))
    assert ds["absentee"] is False and ds["out_of_state"] is True and floored(ds), ds
    assert not_floored(stack(row("TESTOWNER HEIRS", street="0 TEST ST", mail=AWAY)))


def test_needs_a_property():
    assert not_floored(stack(row("TESTOWNER HEIRS", street=None, parcel=None, mail=OUT)))


def test_a_floor_never_opens_hot_or_lowers():
    for t in ("WARM", "HOT"):
        d = {"estate_proof": ["owner_name"], "absentee": True}
        assert D._tier_floor(d, t) == t and "tier_floor" not in d and "labels" not in d


@pytest.mark.parametrize("cap", [
    {"stale_reason": "sale passed"}, {"surviving_senior_debt_risk": True},
    {"scope_capped": "flip_outside_footprint"}, {"unscored_category": "listed_for_sale"},
    {"sc_sold": {"status": sorted(D.SOLD_OUT_OF_DISTRESS)[0]}},
])
def test_cold_blockers_hold(cap):
    ds = {"estate_proof": ["owner_name"], "absentee": True, **cap}
    assert D._derive_tier(ds, False, False) == "COLD" and not_floored(ds)


@pytest.mark.parametrize("kw", [
    dict(title_risk={"surviving_senior_debt_risk": True}),
    dict(board_category="listed_for_sale"),
])
def test_cold_blockers_through_the_scorer(kw):
    ds = stack(row("TESTOWNER HEIRS", **kw))
    assert ds["tier"] == "COLD" and not_floored(ds), ds


def test_sold_property_gets_no_stack():
    li = row("TESTOWNER HEIRS", sold_confirmed=True)
    D.score_board([li], today=TODAY)
    assert "distress_stack" not in li.raw


def test_vacant_lot_with_an_heir_name_is_warm_by_the_estate_fact():
    assert floored(stack(row("TESTOWNER HEIRS", vacant_lot={"land_use": "VACANT"})))
    assert not_floored(stack(row("TESTOWNER ALPHA LIFE ESTATE", vacant_lot={"land_use": "VACANT"})))


def test_a_tax_hold_does_not_block_it():
    ds = {"estate_proof": ["owner_name"], "absentee": True, "held_signals": [D.TAX_HELD_ONE_YEAR]}
    assert D._derive_tier(ds, False, False) == "WARM" and floored({**ds, "tier": "WARM"})


def test_retraction_agrees_with_the_scorer():
    li = row("TESTOWNER HEIRS")
    ds = stack(li)
    ds["equity_band"] = "high"
    assert D.retract_equity_rank(li)
    after = li.raw["distress_stack"]
    assert floored(after) and after["labels"].count(D.LABEL_DEATH_NOT_VERIFIED) == 1


def test_heir_roll_parcels_already_scored_are_left_alone():
    li = row("TESTOWNER HEIRS", source="counties_nc.nc_heir_estate_parcels", listing_type="estate_lead")
    li.raw["distress_stack"] = {"tier": "COLD"}
    D.score_board([li], today=TODAY)
    assert li.raw["distress_stack"] == {"tier": "COLD"}


# --- the streamed scorer (the write path) must judge proof from the same facts ----------------

STREAM_ROWS = {
    "marriage_record": dict(source="counties_sc.sc_probate_net", listing_type="probate_notice",
                            sc_probate_net={"record_kind": "marriage"}),
    "lis_pendens_placed": dict(source="counties_sc.horry_probate", listing_type="probate_notice",
                               lis_pendens_resolution={"matched_owner": "ALPHA TESTOWNER"}),
    "probate_record": dict(source="counties_sc.sc_probate_net", listing_type="probate_notice",
                           sc_probate_net={"record_kind": "probate"}),
    "obituary": dict(obituary={"name": "Alpha Testowner"}, relationship_signal={"kind": "probate"}),
    "obituary_match": dict(obituary_match={"status": "attached"},
                           relationship_signal={"kind": "probate"}),
}


@pytest.mark.parametrize("name", sorted(STREAM_ROWS))
def test_streamed_projection_scores_like_the_full_row(name):
    full = row(street="0 TEST ST", mail=OUT, **STREAM_ROWS[name])
    slim = B._light_listing_for_scoring(full.model_dump(mode="json"))
    ds = stack(full)
    assert stack(slim) == ds
    assert floored(ds) == (name == "probate_record"), ds


# --- a county verdict removes the heir-roll proof ---------------------------------------------

def verdict(governs, answer="refuted", expires="2027-06-01"):
    return [{"signal": "heir_roll", "verdict": answer, "governs": list(governs),
             "checked_at": "2026-12-01T00:00:00+00:00", "expires_at": f"{expires}T00:00:00+00:00"}]


HEIR = {"owner_of_record": "TESTOWNER ALPHA", "match": "heirs"}


def heir_row(**kw):
    return row(heir_estate=dict(HEIR), source="counties_nc.nc_tax_roll_test", **kw)


@pytest.mark.parametrize("answer", ["refuted", "stale"])
@pytest.mark.parametrize("governs", [("estate_lead", "probate_deed"), ("estate_lead",)])
def test_a_county_verdict_removes_the_roll_proof(answer, governs):
    ds = stack(heir_row(verification=verdict(governs, answer)))
    assert "estate_proof" not in ds and not_floored(ds) and ds["tier"] == "COLD", ds


@pytest.mark.parametrize("v", [
    verdict(("probate_deed",)),                      # another source's deed claim only
    verdict(("estate_lead",), expires="2026-12-01"),  # expired
    verdict(("estate_lead",), answer="confirmed"),
])
def test_the_roll_proof_stays_otherwise(v):
    ds = stack(heir_row(verification=v))
    assert ds["estate_proof"] == ["county_heir_roll"] and floored(ds), ds


# --- a life estate written only as wording in the roll block ----------------------------------

@pytest.mark.parametrize("oor", ["ALPHA TESTOWNER LIFE ESTATE", "ALPHA TESTOWNER (LIFE-ESTATE)",
                                 "ALPHA TESTOWNER (LIFE EST)", "ALPHA TESTOWNER LIFE ESTATE OF"])
def test_life_estate_wording_in_the_roll_block_is_not_proof(oor):
    ds = stack(row(heir_estate={"owner_of_record": oor, "match": "estate"}))
    assert "estate_proof" not in ds and not_floored(ds), ds


def test_heirs_beside_a_life_estate_is_still_roll_proof():
    ds = stack(row(heir_estate={"owner_of_record": "ALPHA HEIRS (LIFE EST)", "match": "heirs"}))
    assert ds["estate_proof"] == ["county_heir_roll"] and floored(ds), ds


# --- an ended roll claim is not revived by "HEIRS" in an owner name ---------------------------

GROUP = "2370-11-2222"         # long enough for the scorer to group sibling rows on it


@pytest.mark.parametrize("answer", ["refuted", "stale"])
@pytest.mark.parametrize("claim", [
    dict(heir_estate=dict(HEIR)),
    dict(source="counties_nc.nc_heir_estate_parcels", listing_type="estate_lead"),
    dict(source="counties_sc.sc_heir_estate_parcel_cache", listing_type="estate_lead"),
])
def test_an_ended_roll_claim_takes_the_heirs_name_with_it(answer, claim):
    v = verdict(("estate_lead",), answer)
    li = row("TESTOWNER HEIRS", verification=v, **claim)
    assert D.estate_proof(li, {"estate_lead"}) == set()
    ds = stack(li)
    assert "estate_proof" not in ds and not_floored(ds) and ds["tier"] == "COLD", ds


@pytest.mark.parametrize("sibling_first", [False, True])
def test_an_ended_roll_claim_covers_the_sibling_row_name(sibling_first):
    rows = [heir_row(parcel=GROUP, verification=verdict(("estate_lead",))),
            row("TESTOWNER HEIRS", parcel=GROUP)]
    ds = stack(*(rows[::-1] if sibling_first else rows))
    assert rows[1].raw["distress_stack"] == ds                 # one parcel group
    assert "estate_proof" not in ds and not_floored(ds) and ds["tier"] == "COLD", ds


def test_an_ended_roll_claim_leaves_another_parcel_alone():
    other = row("TESTOWNER HEIRS", parcel="9990-11-2222")
    stack(heir_row(parcel=GROUP, verification=verdict(("estate_lead",))), other)
    assert floored(other.raw["distress_stack"])


def test_a_probate_case_survives_an_ended_roll_claim():
    case = row("TESTOWNER HEIRS", street="0 TEST ST", mail=OUT, parcel=GROUP,
               probate={"decedent": "Alpha Testowner", "es_case_number": "2026ES0000001"})
    roll = row("TESTOWNER HEIRS", street="0 TEST ST", mail=OUT, parcel=GROUP, heir_estate=dict(HEIR),
               verification=verdict(("estate_lead",)))
    ds = stack(roll, case)
    assert ds["estate_proof"] == ["probate_case"] and ds["tier"] == "WARM", ds


@pytest.mark.parametrize("v", [
    verdict(("probate_deed",)),
    verdict(("estate_lead",), expires="2026-12-01"),
    verdict(("estate_lead",), answer="confirmed"),
])
def test_the_heirs_name_stays_otherwise(v):
    ds = stack(row("TESTOWNER HEIRS", parcel=GROUP, heir_estate=dict(HEIR), verification=v),
               row("TESTOWNER HEIRS", parcel=GROUP))
    assert ds["estate_proof"] == ["county_heir_roll", "owner_name"] and floored(ds), ds


def test_a_company_or_church_name_is_not_proof_of_a_death():
    from foreclosure_scraper.distress_score import _name_proves_estate
    for name in ("HEIR PROPERTIES LLC", "JOINT HEIRS MINISTRIES INC", "ESTATE OF MIND LLC",
                 "HEIRS OF GRACE CHURCH"):
        assert not _name_proves_estate(name), name
    for name in ("ESTATE OF JOHN DOE", "DOE JOHN HEIRS", "DOE JANE DECEASED"):
        assert _name_proves_estate(name), name
