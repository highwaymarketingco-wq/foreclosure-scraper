"""Relationship-signal rules of 2026-12-23 (hand-read tallies: shared note
relationship_signal_hand_read_tallies_2026-12-22.md). Each rule has its own switch in
distress_score so it can be dry-run alone."""
from datetime import date, timedelta

from foreclosure_scraper import distress_score as dsm
from foreclosure_scraper.distress_score import _score_group
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 23)


def _row(tag=None, *, parcel="000-00-00-001", address=None, owner="DOE JOHN Q", **raw):
    if tag:
        raw["relationship_signal"] = tag
    return Listing(source="test", source_url="http://x", listing_type=ListingType.DISTRESSED, state="NC",
                   county="Onslow", parcel_id=parcel, street_address=address, owner_name=owner, raw=raw)


def test_a_probate_signal_on_a_row_with_no_parcel_and_no_address_does_not_score():
    tag = {"kind": "probate", "keyword": "ESTATE OF"}
    ds = _score_group([_row(tag, parcel=None)], {}, TODAY)
    assert "probate_deed" not in ds["signals"] and dsm.RELATIONSHIP_HELD_NO_PROPERTY in ds["held_signals"]
    assert "probate_deed" in _score_group([_row(tag)], {}, TODAY)["signals"]                      # a parcel
    assert "probate_deed" in _score_group([_row(tag, parcel=None, address="1 Main St")], {}, TODAY)["signals"]


def test_the_heir_roll_tag_scores_only_with_heir_roll_data_on_the_row():
    tag = {"kind": "probate", "keyword": "heir_estate_owner_of_record"}
    ds = _score_group([_row(tag, owner="CITY OF JACKSONVILLE")], {}, TODAY)
    assert "probate_deed" not in ds["signals"] and dsm.PROBATE_HELD_NO_ROLL_DATA in ds["held_signals"]
    assert "probate_deed" in _score_group([_row(tag, owner="DOE JOHN Q HEIRS")], {}, TODAY)["signals"]
    assert "probate_deed" in _score_group(
        [_row(tag, heir_estate={"owner_of_record": "DOE JOHN Q HEIRS"})], {}, TODAY)["signals"]


def test_a_divorce_party_with_a_different_suffix_is_not_the_owner():
    from foreclosure_scraper.enrichment_amount_owed import promote_tax_owed_amount_owed
    from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed

    def row(owner):
        raw = {"divorce": {"case_count": 1, "cases": [{"filed_date": "2025-06-01", "role": "Defendant",
                                                         "parties": "ROBERT K BYRD JR vs. JANE BYRD"}]},
               "county_deed_ref": {"date": "2012-02-01"},
               "qpaybill_roll": {"identification_no": "000-00-00-001", "balance_owed": 2400.0,
                                 "years_unpaid": ["2024", "2025"], "all_unpaid_years": ["2024", "2025"]}}
        li = Listing(source="counties_nc.nc_its_public_tax", source_url="http://x",
                     listing_type=ListingType.TAX_LIEN, state="NC", county="Onslow",
                     parcel_id="000-00-00-001", owner_name=owner, judgment_amount=2400.0, raw=raw)
        enrich_tax_owed([li], today=TODAY)
        promote_tax_owed_amount_owed([li])
        return li

    ds = _score_group([row("BYRD ROBERT K")], {}, TODAY)
    assert "divorce" not in ds["signals"] and dsm.DIVORCE_HELD_SUFFIX in ds["held_signals"]
    assert "divorce" in _score_group([row("BYRD ROBERT K JR")], {}, TODAY)["signals"]


# ---------------------------------------------------------------- absentee needs a real house number
def _abs_row(address, *, situs=None, mailing="12 OAK ST RALEIGH NC 27601", out_of_state=False, gis=None):
    om = {"mailing": mailing, "absentee": True, "out_of_state": out_of_state}
    if situs is not None:
        om["situs"] = situs
    raw = {"owner_mailing": om}
    if gis:
        raw["gis"] = gis
    return Listing(source="test", source_url="http://x", listing_type=ListingType.DISTRESSED, state="NC",
                   county="Burke", parcel_id="000-00-00-009", street_address=address, owner_name="DOE JOHN Q",
                   raw=raw)


def test_absentee_is_unknown_when_the_situs_has_a_zero_house_number():
    ds = _score_group([_abs_row("0 Pine Mountain Dr")], {}, TODAY)
    assert ds["absentee"] is False and ds["absentee_unknown"] == dsm.ABSENTEE_UNKNOWN_NO_HOUSE_NUMBER


def test_absentee_is_unknown_when_there_is_no_situs_at_all():
    ds = _score_group([_abs_row(None)], {}, TODAY)
    assert ds["absentee"] is False and ds["absentee_unknown"] == dsm.ABSENTEE_UNKNOWN_NO_HOUSE_NUMBER
    ds = _score_group([_abs_row("Mount Vernon Church Rd")], {}, TODAY)          # a bare road name
    assert ds["absentee"] is False


def test_absentee_stands_with_a_real_house_number_and_the_stored_situs_is_read_first():
    ds = _score_group([_abs_row("1640 Falls Rd NW")], {}, TODAY)
    assert ds["absentee"] is True and "absentee_unknown" not in ds
    # the situs stored with the mailing wins over the row's own address; then the GIS situs
    assert _score_group([_abs_row("1640 Falls Rd NW", situs="0 Falls Rd")], {}, TODAY)["absentee"] is False
    assert _score_group([_abs_row("0 Falls Rd", gis={"situs": "1640 Falls Rd NW"})], {}, TODAY)["absentee"] is True


def test_out_of_state_is_kept_without_a_comparable_situs():
    with_oos = _score_group([_abs_row("0 Pine Mountain Dr", mailing="5 ELM ST TAMPA FL 33601", out_of_state=True)], {}, TODAY)
    without = _score_group([_abs_row("0 Pine Mountain Dr")], {}, TODAY)
    assert with_oos["out_of_state"] is True and with_oos["absentee"] is False
    assert with_oos["score"] == without["score"] + 4


# ---------------------------------------------------------------- demolition permits: open or recent
def _permit_row(latest, status="Complete"):
    return Listing(source="counties_nc.nc_metro_demolition_permits", source_url="http://x",
                   listing_type=ListingType.DISTRESSED, state="NC", county="Mecklenburg", parcel_id="06511308",
                   street_address="340 HARRISON ST",
                   raw={"demolition_permit": {"feed": "mecklenburg", "count": 1, "latest_date": latest,
                                              "permits": [{"permit": "B1", "status": status, "date": latest}]}})


def test_a_completed_old_permit_adds_no_score_and_says_the_parcel_may_be_vacant_land():
    ds = _score_group([_permit_row("2011-06-20")], {}, TODAY)
    assert "distressed" not in ds["signals"]
    assert "demolition completed on 2011-06-20: parcel may be vacant land" in ds["held_signals"]


def test_a_recent_or_open_permit_still_scores():
    recent = (TODAY - timedelta(days=700)).isoformat()
    assert "distressed" in _score_group([_permit_row(recent)], {}, TODAY)["signals"]
    assert "distressed" not in _score_group([_permit_row((TODAY - timedelta(days=800)).isoformat())], {}, TODAY)["signals"]
    assert "distressed" in _score_group([_permit_row("2011-06-20", status="Issued")], {}, TODAY)["signals"]


def test_a_permit_with_no_date_does_not_score_and_other_distressed_sources_are_untouched():
    row = _permit_row("2011-06-20"); row.raw["demolition_permit"] = {"permits": []}
    assert "distressed" not in _score_group([row], {}, TODAY)["signals"]
    other = Listing(source="counties_nc.somewhere_condemned", source_url="http://x", listing_type=ListingType.DISTRESSED,
                    state="NC", county="Wake", parcel_id="P1", street_address="1 A St", raw={})
    assert "distressed" in _score_group([other], {}, TODAY)["signals"]


# ---------------------------------------------------------------- a permit row's mailing is the permit-time owner's
def _permit_with_mailing(owner, record_owner=None, **om):
    row = _permit_row("2011-06-20")
    row.raw["owner_mailing"] = {"owner": owner, "mailing": "12 OAK ST LAS VEGAS NV 89119", "situs": "340 HARRISON ST",
                                "absentee": True, "out_of_state": True, "source": "demolition_permits_mecklenburg", **om}
    if record_owner:
        row.raw["gis_attrs_full"] = {"full_owner_name": record_owner}
    return row


def test_a_permit_rows_mailing_feeds_nothing_unless_its_owner_is_the_parcel_records_owner():
    ds = _score_group([_permit_with_mailing("BOB ESTES", "WATTS GARRETT CHRISTOPHER")], {}, TODAY)
    assert (ds["absentee"], ds["out_of_state"], ds["contactable"]) == (False, False, False)
    assert ds["mailing_set_aside"] == dsm.PERMIT_MAILING_SET_ASIDE
    ds = _score_group([_permit_with_mailing("BOB ESTES")], {}, TODAY)                 # no parcel record owner on the row
    assert ds["contactable"] is False
    ds = _score_group([_permit_with_mailing("ESTES BOB", "BOB ESTES JR")], {}, TODAY)  # same owner: used
    assert (ds["absentee"], ds["out_of_state"], ds["contactable"]) == (True, True, True) and "mailing_set_aside" not in ds


def test_a_mailing_on_any_other_source_is_untouched_by_the_permit_rule():
    ds = _score_group([_abs_row("1640 Falls Rd NW")], {}, TODAY)
    assert ds["absentee"] is True and ds["contactable"] is True and "mailing_set_aside" not in ds
