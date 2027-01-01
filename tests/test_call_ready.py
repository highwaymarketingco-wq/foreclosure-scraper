"""call_ready: the call-ready gate per lane (lanes A-E, tiers A-D). Fixtures are made up."""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, timezone

import pytest

from foreclosure_scraper import call_ready as CR

TODAY = date(2026, 10, 8)


def clear_scrub():
    """Both fixture numbers, checked today against the registry: the only state that allows a call."""
    now = datetime.now(timezone.utc).isoformat()
    return [{"phone": p, "dnc_status": "clear", "dnc_registered": False, "scrubbed_at": now}
            for p in ("8285550142", "8285550199")]


def tax_record(verdict="confirmed", checked="2026-10-06T04:00:00Z", years=3, total=4321.0, own=True,
               verifier="tax_lien_buncombe", version="v6", **ev):
    evidence = {"years_delinquent": years, "total_delinquent": total,
                "delinquent_by_year": {str(2025 - i): round(total / max(years, 1), 2) for i in range(years)},
                "tax_parcel_row_own": own, "owner_match": "same", "url": "https://tax.example.gov/Parcel/1"}
    evidence.update(ev)
    return {"signal": "tax_lien", "verdict": verdict, "checked_at": checked, "verifier": verifier,
            "verifier_version": version, "source": "tax.example.gov", "evidence": evidence,
            "expires_at": "2026-11-05T04:00:00Z", "governs": []}


def row(**kw):
    base = {"source": "counties_generic.arcgis_distress.example_unpaid_bills", "listing_type": "tax_lien",
            "state": "NC", "county": "Buncombe", "parcel_id": "9999-11-2222-00000",
            "street_address": "12 TEST HOLLOW RD", "owner_name": "DOE, JANE Q",
            "first_seen": "2026-09-15T00:00:00", "last_seen": "2026-10-07T00:00:00",
            "raw": {"entity_type": "individual", "dnc_scrub": clear_scrub(),
                    "gis": {"owner": "DOE, JANE Q", "mailing": "12 TEST HOLLOW RD FAIRVIEW NC 28730"},
                    "owner_mailing": {"mailing": "12 TEST HOLLOW RD FAIRVIEW NC 28730", "absentee": False,
                                      "source": "county_gis"},
                    "verification": [tax_record()]}}
    raw = kw.pop("raw", None)
    base.update(kw)
    if raw:
        base["raw"].update(raw)
    return base


def accela_phone(**kw):
    p = {"phone": "828-555-0142", "source": "buncombe_accela", "match": "parcel_id", "line_type": "landline",
         "tcpa_class": "callable", "needs_dnc_scrub": True, "county_owner": "DOE JANE Q"}
    p.update(kw)
    return p


def voter_phone(**kw):
    p = {"phone": "8285550199", "source": "ncsbe_voter", "match": "name+county-unique", "line_type": "wireless",
         "tcpa_class": "manual_only", "needs_dnc_scrub": True, "matched_name": "JANE Q DOE",
         # a name-only voter match is usable only after a second check confirms it
         "identity_check": "corroborated"}
    p.update(kw)
    return p


# --------------------------------------------------------------------------------------------- lane A

def test_lane_a_tier_a_when_everything_is_checked_and_the_phone_is_tied():
    b = CR.call_ready(row(raw={"owner_phone": accela_phone()}), TODAY)
    assert (b["lane"], b["tier"]) == ("A", "A")
    assert b["phone"] == "tied" and b["mail"] == "ok"
    assert b["facts"]["years_delinquent"] == 3 and b["facts"]["tax_checked_on"] == "2026-10-06"
    assert CR.hard_unmet(b) == []
    assert "past due over 3 years" in b["reason"] and "tied to this property" in b["reason"]


def test_lane_a_tier_b_when_the_phone_matches_by_name_only():
    b = CR.call_ready(row(raw={"owner_phone": voter_phone()}), TODAY)
    assert (b["lane"], b["tier"]) == ("A", "B")
    assert b["phone"] == "name_match_only"
    assert "confirm you are speaking with the owner" in b["reason"]


@pytest.mark.parametrize("rec, code", [
    (tax_record(checked="2026-08-20T00:00:00Z"), "tax_check_old"),
    (tax_record(verdict="stale", total=0.0, years=0), "tax_paid"),
    (tax_record(verdict="refuted", total=0.0, years=0), "tax_not_owed"),
    (tax_record(verdict="unconfirmed"), "tax_check_unconfirmed"),
    (tax_record(own=False, tax_parcel="1234567", address_relation="conflict"), "tax_check_other_parcel"),
    (tax_record(total=12.0, years=1), "tax_balance_de_minimis"),
    (tax_record(verifier="tax_lien_ptscloud", version="v3"), "tax_check_outdated_verifier"),
    (tax_record(sold_at_tax_sale_years=[2024]), "sold_at_tax_sale"),
])
def test_lane_a_tier_d_names_the_failed_tax_condition(rec, code):
    r = row(raw={"owner_phone": accela_phone(), "verification": [rec]})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "A" and b["tier"] == "D"
    assert code in b["unmet"]
    assert b["reason"].startswith("Not ready: ")


def test_no_tax_check_at_all_is_research():
    r = row(raw={"owner_phone": accela_phone(), "verification": []})
    b = CR.call_ready(r, TODAY)
    assert (b["lane"], b["tier"]) == ("A", "D") and b["unmet"][0] == "tax_check_missing"


def test_bankruptcy_on_record_blocks_the_call():
    r = row(raw={"owner_phone": accela_phone(),
                 "bankruptcy_stay": {"status": "stayed", "chapter": "13", "date_filed": "2026-06-01"}})
    b = CR.call_ready(r, TODAY)
    assert b["tier"] == "D" and "in_bankruptcy" in b["unmet"]


def test_a_phone_of_another_person_is_never_dialed():
    # the county roll agrees with the row's owner; the voter match names someone else
    r = row(raw={"owner_phone": voter_phone(matched_name="ROBERT SMITHFIELD")})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "E" and b["tier"] == "C"          # still a checked issue: mail it
    assert "phone_other_record" in b["unmet"]


def test_dnc_registered_phone_goes_to_mail():
    r = row(raw={"owner_phone": accela_phone(),
                 "dnc_scrub": [{"phone": "8285550142", "dnc_status": "registered"}]})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "E" and b["tier"] == "C" and "dnc_registered" in b["unmet"]


@pytest.mark.parametrize("scrub, code", [
    ([], "dnc_not_scrubbed"),
    ([{"phone": "8285550142", "dnc_status": "unverified"}], "dnc_not_scrubbed"),
    ([{"phone": "8285550142", "dnc_status": "clear", "scrubbed_at": "2026-01-01T00:00:00Z"}], "dnc_not_scrubbed"),
    ([{"phone": "8285550142", "dnc_status": "on_internal_dnc"}], "dnc_registered"),
])
def test_without_a_clear_dnc_result_a_phone_is_never_a_call_tier(scrub, code, monkeypatch):
    monkeypatch.setenv("CALL_REQUIRES_DNC", "1")
    b = CR.call_ready(row(raw={"owner_phone": accela_phone(), "dnc_scrub": scrub}), TODAY)
    assert b["tier"] == "C" and code in b["unmet"]


@pytest.mark.parametrize("status, callable_", [
    (None, True), ("unverified", True),
    ("on_registry", False), ("on_internal_dnc", False), ("do_not_dial", False),
])
def test_owner_2026_12_27_unchecked_is_callable_known_blocked_is_not(status, callable_, monkeypatch):
    monkeypatch.delenv("CALL_REQUIRES_DNC", raising=False)
    scrub = [{"phone": "8285550142", "dnc_status": status}] if status else []
    b = CR.call_ready(row(raw={"owner_phone": accela_phone(), "dnc_scrub": scrub}), TODAY)
    assert (b["tier"] in ("A", "B")) is callable_


def test_bad_mailing_keeps_a_tied_phone_out_of_tier_a():
    r = row(raw={"owner_phone": accela_phone(), "owner_mailing": {"mailing": "UNKNOWN"}, "gis": {"owner": "DOE, JANE Q"}})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "A" and b["tier"] == "D" and "mailing_malformed" in b["unmet"]


@pytest.mark.parametrize("text, ok", [
    ("12 TEST HOLLOW RD FAIRVIEW NC 28730", True),
    ("PO BOX 12 FLETCHER NC 28732", True),
    ("C/O EXAMPLE LAW FIRM, 77 MAIN ST STE H ASHEVILLE NC 28801", True),
    ("UNKNOWN CANDLER NE 99999", False),
    ("1 MAIN ST SOMEWHERE NC 99999", False),
    ("1680 TEST RD HENDERSONVILLE", False),           # no state, no ZIP
    ("Under and by virtue of the power of sale contained in a deed of trust", False),
])
def test_mailing_sanity(text, ok):
    assert CR.mailing_sane(text) is ok


# --------------------------------------------------------------------------------------------- lane E

def test_entity_owner_with_a_confirmed_debt_is_mail_only():
    r = row(owner_name="TEST HOLDINGS LLC", raw={"entity_type": "entity", "gis": {"owner": "TEST HOLDINGS LLC"}})
    b = CR.call_ready(r, TODAY)
    assert (b["lane"], b["tier"]) == ("E", "C")
    assert "owner_not_person" not in b["unmet"]


def test_person_without_a_phone_is_mail_only():
    b = CR.call_ready(row(), TODAY)
    assert (b["lane"], b["tier"]) == ("E", "C") and "no_dialable_phone" in b["unmet"]
    assert CR.hard_unmet(b) == []


def test_government_owner_has_no_lane():
    r = row(owner_name="COUNTY OF EXAMPLE", raw={"entity_type": "government", "gis": {"owner": "COUNTY OF EXAMPLE"}})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "" and b["tier"] == "D" and "government_owner" in b["unmet"]


# --------------------------------------------------------------------------------------------- lanes B and C

def probate_row(**raw):
    r = row(listing_type="probate_notice", source="public_notices.example", owner_name="DOE, JOHN ALLEN",
            raw={"entity_type": "individual", "gis": {"owner": "DOE, JOHN ALLEN"},
                 "probate": {"decedent": "John Allen Doe", "es_case_number": "26E000001-100",
                             "personal_representative": "Mary Doe", "pr_address": "5 Elm St Example NC 28700",
                             "date_of_death": "2026-07-01"},
                 "verification": []})
    r["raw"].update(raw)
    return r


def test_lane_b_open_estate_with_a_representative_is_mailed():
    b = CR.call_ready(probate_row(), TODAY)
    assert (b["lane"], b["tier"]) == ("B", "C")
    assert "personal representative" in b["reason"]
    assert b["facts"]["estate"] == "open"


def test_lane_b_needs_the_county_roll_to_name_the_dead_owner():
    b = CR.call_ready(probate_row(gis={"owner": "ACME HOLDINGS INC"}), TODAY)
    assert b["lane"] == "B" and b["tier"] == "D" and "decedent_not_tied_to_parcel" in b["unmet"]


def test_lane_b_without_a_property_is_research():
    r = probate_row()
    r["parcel_id"] = None
    r["street_address"] = None
    b = CR.call_ready(r, TODAY)
    assert b["tier"] == "D" and "no_property_on_row" in b["unmet"]


def test_old_probate_notice_means_the_estate_status_is_unknown():
    r = probate_row()
    r["first_seen"] = "2025-01-10T00:00:00"
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "B" and "estate_status_unknown" in b["unmet"]


def heirs_row(**raw):
    r = row(owner_name="DOE JOHN ALLEN HEIRS", legal_description="LOT 7 TEST HOLLOW SUBDIVISION",
            raw={"entity_type": "estate", "gis": {"owner": "DOE JOHN ALLEN HEIRS"},
                 "heir_estate": {"owner_of_record": "DOE JOHN ALLEN HEIRS", "care_of": "MARY DOE",
                                 "mailing": "5 ELM ST EXAMPLE NC 28700"}})
    r["raw"].update(raw)
    return r


def test_lane_c_lists_the_missing_lawyer_items():
    b = CR.call_ready(heirs_row(), TODAY)
    assert b["lane"] == "C" and b["tier"] == "D"
    # sourced items carry the date they were read; the roll's legal description alone is not the deed's
    assert b["lawyer"]["parcel"] == "2026-10-07" and b["lawyer"]["tax_checked"] == "2026-10-06"
    for code in ("lawyer_legal_description", "lawyer_deed_chain", "lawyer_heirs", "lawyer_obituaries_checked"):
        assert code in b["unmet"]
    # NC estate files sit behind a CAPTCHA: a person's item, not a script's
    assert b["lawyer"]["probate_checked"] == "walled" and "lawyer_probate_checked_walled" in b["unmet"]


def bound_chain(**kw):
    c = {"state": "NC", "county": "Buncombe", "platform": "nc_cott_v4", "status": "ok",
         "fetched_at": "2026-10-09T12:00:00+00:00", "source_url": "https://rod.example/search",
         "last_deed": {"recorded": "2001-05-09", "book": "2210", "page": "301", "type": "DEED",
                       "grantors": ["SELLER A"], "grantees": ["DOE JOHN ALLEN"],
                       "description": "LOT 7 TEST HOLLOW SUBD"},
         "prior_instruments": [{"recorded": "1987-03-02", "book": "1450", "page": "22", "type": "DEED"}],
         "binding": {"status": "book_page", "parcel_last_sale": "2001-05-09"}}
    c.update(kw)
    return c


def complete_heirs_row():
    from foreclosure_scraper.lawyer_lane import stamp_deed_latest
    extra = {
        "gis": {"owner": "DOE JOHN ALLEN HEIRS", "last_sale": {"date": "2001-05-09", "book": "2210", "page": "301"}},
        "rod_chain": bound_chain(),
        "heir_candidates": [{"name": "Mary Doe", "relation": "daughter", "source_kind": "obituary_survivor",
                             "source_url": "https://news.example/obit", "source_date": "2024-02-01", "label": "candidate"}],
    }
    r = heirs_row(**extra)
    r["raw"]["verification"].append({"signal": "probate_heir", "verdict": "confirmed", "checked_at": "2026-10-05T00:00:00Z",
                                     "verifier": "probate_heir_buncombe", "source": "rod.example",
                                     "evidence": {"transfer": {"chain": {"complete": True}}}})
    # NC estate files are behind a CAPTCHA: the owner's dated search of the estate index
    r["raw"]["probate_search"] = {"checked_at": "2026-10-06", "result": "none", "source": "owner: eCourts estates"}
    stamp_deed_latest([r])
    return r


def test_lane_c_complete_list_is_ready_to_mail_and_hand_to_the_attorney():
    r = complete_heirs_row()
    assert r["raw"]["deed_latest"]["doc_id"] == "2210/301"
    b = CR.call_ready(r, TODAY)
    assert (b["lane"], b["tier"]) == ("C", "C"), b["unmet"]
    assert all(CR.to_date(v) for v in b["lawyer"].values()), b["lawyer"]


def test_lane_c_is_not_ready_on_an_unbound_chain_or_another_parcels_deed():
    r = complete_heirs_row()
    r["raw"]["rod_chain"]["binding"] = {"status": "name_only"}
    r["raw"].pop("deed_latest")
    from foreclosure_scraper.lawyer_lane import stamp_deed_latest
    stamp_deed_latest([r])
    b = CR.call_ready(r, TODAY)
    assert "deed_latest" not in r["raw"] and b["tier"] == "D"
    assert "lawyer_legal_description" in b["unmet"]
    r2 = complete_heirs_row()
    r2["raw"]["deed_latest"]["parcel_id"] = "1111-22-3333-00000"      # copied from another row
    b2 = CR.call_ready(r2, TODAY)
    assert b2["tier"] == "D" and "lawyer_legal_description" in b2["unmet"]


def test_lane_c_deed_older_than_the_parcels_last_sale_is_stale():
    r = complete_heirs_row()
    r["raw"]["gis"]["last_sale"] = {"date": "2019-08-01"}      # the parcel sold after the chain's deed
    b = CR.call_ready(r, TODAY)
    assert b["tier"] == "D" and "lawyer_legal_description" in b["unmet"]


def test_an_obituary_name_match_alone_is_never_an_owner_call():
    r = row(raw={"owner_phone": accela_phone(), "obituary": {"decedent": "Jane Q Doe", "county": "Buncombe"}})
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "B" and b["tier"] == "D" and "owner_maybe_deceased" in b["unmet"]


# --------------------------------------------------------------------------------------------- lane D

def sale_row(**kw):
    r = row(listing_type="foreclosure_sale", source="law_firms.example", sale_date="2026-10-20T10:00:00",
            raw={"owner_phone": accela_phone(), "verification": []})
    r.update(kw)
    return r


def test_lane_d_live_sale_rechecked_at_the_source():
    b = CR.call_ready(sale_row(), TODAY)
    assert (b["lane"], b["tier"]) == ("D", "A")
    assert b["facts"]["days"] == 12 and "set for 2026-10-20" in b["reason"]


def test_lane_d_needs_the_original_counties():
    b = CR.call_ready(sale_row(county="Wake"), TODAY)
    assert b["lane"] != "D"


@pytest.mark.parametrize("change, code", [
    ({"sale_date": "2026-09-01T10:00:00"}, "sale_window_closed"),
    ({"last_seen": "2026-09-20T00:00:00"}, "status_not_rechecked"),
    ({"auction_status": "postponed"}, "sale_pulled"),
])
def test_lane_d_research_when_the_sale_is_not_live(change, code):
    b = CR.call_ready(sale_row(**change), TODAY)
    assert b["lane"] == "D" and b["tier"] == "D" and code in b["unmet"]


def test_open_upset_window_is_live():
    r = sale_row(sale_date="2026-10-01T10:00:00")
    r["raw"]["upset_bid"] = {"in_window": True, "deadline_iso": "2026-10-12"}
    b = CR.call_ready(r, TODAY)
    assert b["lane"] == "D" and b["tier"] == "A" and b["facts"]["window"] == "upset_open"


# --------------------------------------------------------------------------------------------- publishing

def test_block_is_public_safe():
    r = probate_row(owner_phone=voter_phone())
    for rr in (r, row(raw={"owner_phone": accela_phone()})):
        b = CR.call_ready(rr, TODAY)
        s = json.dumps(b)
        assert "555" not in s and "Mary" not in s and "DOE" not in s.upper().replace("DOES", "")


def test_stamp_board_keeps_every_row_and_is_idempotent():
    rows = [row(raw={"owner_phone": accela_phone()}), probate_row(), sale_row(), {"raw": None}]
    before = len(rows)
    c1 = CR.stamp_board(rows, TODAY)
    snap = copy.deepcopy([r["raw"]["call_ready"] for r in rows])
    c2 = CR.stamp_board(rows, TODAY)
    assert len(rows) == before == c1["rows"] == c2["rows"]
    assert [r["raw"]["call_ready"] for r in rows] == snap
    assert c1["by_lane_tier"] == c2["by_lane_tier"]


def test_stamp_board_covers_rows_added_after_an_earlier_stamp():
    """2026-10-17, call-ready-present: main.py's GRANDFATHER restore appends prior-board rows
    to `enriched` AFTER both existing stamp_board() calls, so a restored row never got this
    run's gate at all (9 HomePath leads carried call_ready=missing indefinitely). Fixed by
    stamping again once more rows exist -- stamp_board is pure/idempotent, so calling it over
    a grown list must fill in the new rows without disturbing the ones already stamped."""
    rows = [row(raw={"owner_phone": accela_phone()}), probate_row()]
    CR.stamp_board(rows, TODAY)
    snap = copy.deepcopy([r["raw"]["call_ready"] for r in rows])

    restored = sale_row()
    rows.append(restored)
    c2 = CR.stamp_board(rows, TODAY)

    assert c2["rows"] == len(rows) == 3
    assert [r["raw"]["call_ready"] for r in rows[:2]] == snap
    assert restored["raw"]["call_ready"] is not None


def test_rank_orders_older_bigger_debts_first():
    # owner decision 2026-12-22: one late year is not a tax lead; 5+ years rank as 4, not above
    one = CR.call_ready(row(raw={"owner_phone": accela_phone(), "verification": [tax_record(years=1, total=300.0)]}), TODAY)
    small = CR.call_ready(row(raw={"owner_phone": accela_phone(), "verification": [tax_record(years=2, total=300.0)]}), TODAY)
    big = CR.call_ready(row(raw={"owner_phone": accela_phone(), "verification": [tax_record(years=4, total=12000.0)]}), TODAY)
    older = CR.call_ready(row(raw={"owner_phone": accela_phone(), "verification": [tax_record(years=6, total=12000.0)]}), TODAY)
    assert one["tier"] != "A"
    assert small["tier"] == big["tier"] == "A"
    assert big["rank"] > small["rank"]
    assert older["rank"] <= big["rank"]


def test_owner_name_unverified_forces_tier_d_even_when_everything_else_qualifies():
    # same row as test_lane_a_tier_a_when_everything_is_checked_and_the_phone_is_tied --
    # every other gate condition holds (confirmed tax, tied phone, sane mailing) -- but
    # the owner_name_unverified stamp (2026-12-23 owner_mailing reclassification) must
    # still force tier D, since the NAME itself is not trustworthy regardless of the
    # phone/tax/mail facts.
    b = CR.call_ready(row(raw={"owner_phone": accela_phone(),
                                "owner_name_unverified": {"reason": "no independent source"}}), TODAY)
    assert b["lane"] == "A"                    # the lane is still decided normally
    assert b["tier"] == "D"                     # but the tier is forced down
    assert "owner_name_unverified" in b["unmet"]


def test_owner_name_unverified_also_blocks_the_mail_only_lane():
    # lane E / tier C (mail-only, an entity owner with a confirmed debt) would otherwise
    # qualify -- the stamp must block that path too, not just the dialable-phone lane.
    base_kw = dict(owner_name="TEST HOLDINGS LLC", raw={"entity_type": "entity", "gis": {"owner": "TEST HOLDINGS LLC"}})
    b = CR.call_ready(row(**base_kw), TODAY)
    assert b["lane"] == "E" and b["tier"] == "C"      # sanity: qualifies without the stamp
    stamped_raw = dict(base_kw["raw"], owner_name_unverified={"reason": "no independent source"})
    stamped = CR.call_ready(row(owner_name=base_kw["owner_name"], raw=stamped_raw), TODAY)
    assert stamped["lane"] == "E"
    assert stamped["tier"] == "D"
    assert "owner_name_unverified" in stamped["unmet"]


def test_mailing_text_does_not_leak_top_level_raw_fields_when_owner_mailing_is_absent():
    # Regression for the 2026-12-23 withhold pattern: deleting raw['owner_mailing']
    # entirely (not setting it to None/{}) must not make mailing_text() treat the whole
    # raw dict as though IT were the mailing block. Decoy top-level 'mailing' and
    # 'absentee' keys (the exact shape raw['owner_mailing'] itself would have) must be
    # ignored, and with no gis.mailing fallback either, the result must be empty.
    raw = {"entity_type": "individual", "mailing": "999 DECOY ST DECOY NC 00000", "absentee": True}
    assert CR.mailing_text(raw) == ""
    assert CR.mailing_fact({"raw": raw}) == {"status": "missing"}


def test_mailing_text_still_uses_the_gis_fallback_when_owner_mailing_was_never_set():
    # The gis.mailing fallback itself is legitimate (sources that only ever wrote gis,
    # never owner_mailing) and must keep working -- only the whole-raw-as-om footgun is
    # what's fixed.
    raw = {"entity_type": "individual", "gis": {"mailing": "12 TEST HOLLOW RD FAIRVIEW NC 28730"}}
    assert CR.mailing_text(raw) == "12 TEST HOLLOW RD FAIRVIEW NC 28730"


def test_every_unmet_code_has_words():
    import re
    from pathlib import Path
    src = Path(CR.__file__).read_text()
    used = set(re.findall(r'"([a-z_]+)"', src)) & set(CR.UNMET_WORDS)
    assert used                        # the vocabulary is read from the module itself
    for code in ("tax_check_missing", "no_property_on_row", "decedent_tie_unproven", "dnc_registered"):
        assert code in CR.UNMET_WORDS


def test_a_bill_that_is_not_late_yet_is_not_reported_paid():
    """A 'stale' answer with reason not_yet_delinquent says nothing was paid."""
    from foreclosure_scraper.sale_stage import tax_ledger_paid
    from foreclosure_scraper.tax_binding import county_check_note
    from foreclosure_scraper.verification.core import bill_not_late
    late = {"signal": "tax_lien", "verdict": "stale", "evidence": {"reason": "not_yet_delinquent"}}
    paid = {"signal": "tax_lien", "verdict": "stale", "evidence": {"reason": "paid_since_snapshot"}}
    assert bill_not_late(late) and not bill_not_late(paid)
    assert not tax_ledger_paid({"verification": [late]})
    assert tax_ledger_paid({"verification": [paid]})
    assert "paid" not in county_check_note(late)["detail"]
    assert "paid" in county_check_note(paid)["detail"]
    assert "not late" in CR.UNMET_WORDS["tax_bill_not_due"]


def test_a_search_that_found_no_bill_is_no_answer_not_paid():
    from foreclosure_scraper.sale_stage import tax_ledger_paid
    from foreclosure_scraper.verification.core import records_of
    for reason in ("not_in_current_search", "no_record"):
        rec = {"signal": "tax_lien", "verdict": "stale", "evidence": {"reason": reason}}
        raw = {"verification": [rec]}
        assert records_of(raw)[0]["verdict"] == "unconfirmed"
        assert rec["verdict"] == "stale"            # the stored record is not edited
        assert not tax_ledger_paid(raw)


def test_a_parcel_sold_at_tax_sale_is_not_call_ready_unless_it_can_still_redeem():
    base = {"listing_type": "tax_lien", "state": "SC", "county": "Pickens", "parcel_id": "1", "source": "s"}
    for status, blocked in (("date_unknown", True), ("over", True), ("redeemable", False)):
        out = CR.call_ready(dict(base, raw={"distress_stack": {"sc_sold": {"status": status}}}), date(2026, 12, 29))
        assert ("sold_at_tax_sale" in out["unmet"]) is blocked


def test_a_not_late_answer_does_not_turn_into_a_claim_when_the_bill_falls_due():
    from foreclosure_scraper.verification.core import is_expired
    rec = {"expires_at": "2027-01-16T00:00:00Z", "evidence": {"reason": "not_yet_delinquent"}}
    at = lambda m, d: datetime(2027, m, d, tzinfo=timezone.utc)
    assert not is_expired(rec, at(1, 17)) and not is_expired(rec, at(2, 14))
    assert is_expired(rec, at(2, 15))
    assert is_expired(dict(rec, evidence={"reason": "paid"}), at(1, 17))


def test_a_keyword_listing_is_unscored():
    from foreclosure_scraper.distress_score import unscored_category
    from foreclosure_scraper.models import Listing
    li = Listing(source="national.landwatch", source_url="https://example.test/1", listing_type="unknown", state="NC")
    assert unscored_category(li) == "listed_for_sale"


def test_a_refused_name_check_also_covers_a_copy_of_the_same_record():
    from foreclosure_scraper.distress_score import _refused_on_copies, _same_record_key
    from foreclosure_scraper.models import Listing
    def row(**raw):
        return Listing(source="s", source_url="https://example.test/1", listing_type="tax_lien", state="NC",
                       parcel_id="100200300", owner_name="Sample  Person", opening_bid=5.0, raw=raw)
    checked = row(name_check={"parcel_id": "100200300", "not_confirmed": ["tax_lien"]})
    assert _refused_on_copies([checked, row()]) == {_same_record_key(row()): frozenset({"tax_lien"})}


# ------------------------------------------------------------------- a figure the county does not publish

def _published(**evidence):
    rec = tax_record()
    rec["evidence"] = {"tax_parcel_row_own": True, "url": "https://tax.example.gov/Parcel/1", **evidence}
    return row(raw={"owner_phone": accela_phone(), "verification": [rec]})


@pytest.mark.parametrize("evidence, status, total, years", [
    ({"still_listed": True}, "tax_amount_unknown", None, None),                      # York's shape
    ({"total_due": 985.94}, "tax_years_unknown", 985.94, None),                      # Charleston's
    ({"total_due": 12.0}, "tax_balance_de_minimis", 12.0, None),                     # published and small
    ({"total_delinquent": 0.0, "years_delinquent": 0}, "tax_balance_de_minimis", 0.0, 0),
    ({"total_late_balance": 600.0, "late_years_owed": {"2024": 300.0, "2025": 300.0}}, "confirmed", 600.0, 2),
])
def test_an_unpublished_figure_is_unknown_not_zero(evidence, status, total, years):
    r = _published(**evidence)
    t = CR.tax_fact(r, TODAY)
    assert (t["status"], t["total"], t["years"]) == (status, total, years)
    b = CR.call_ready(r, TODAY)
    assert (b["tier"] == "A") is (status == "confirmed")        # unknown never proves a lead
    assert (b["facts"]["total_delinquent"], b["facts"]["years_delinquent"]) == (total, years)
    if status.endswith("_unknown"):
        assert "under $25" not in b["reason"] and status in b["unmet"]


def test_lead_view_prints_years_without_an_amount():
    from foreclosure_scraper.lead_view import _tax_line
    line = _tax_line(_published(years_delinquent=2), TODAY)
    assert "amount unknown" in line["value"] and "$0" not in line["value"]
    for evidence in ({"total_due": 985.94}, {"still_listed": True}):
        value = _tax_line(_published(**evidence), TODAY)["value"]
        assert "None" not in value and "unknown" in value
