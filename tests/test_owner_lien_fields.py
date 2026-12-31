from datetime import date

from foreclosure_scraper import owner_lien_fields as olf

T = date(2026, 12, 29)


def test_names_per_source_and_mismatch():
    row = {"source": "x.tax", "owner_name": "DOE JOHN & DOE JANE", "parcel_id": "1-2",
           "raw": {"gis": {"owner": "ROE RICHARD"}}}
    rec = olf.owner_record(row)
    assert rec["class"] == "co-owners" and rec["mismatch"] is True
    assert [e["kind"] for e in rec["by_source"]] == ["listing", "appraisal record"]


def test_estate_flag_keeps_raw_text():
    rec = olf.owner_record({"source": "x", "owner_name": "DOE JOHN HEIRS", "raw": {}})
    assert rec["estate_named"] and rec["estate_text"] == "DOE JOHN HEIRS" and rec["mismatch"] is None


def test_mortgage_needs_parcel_binding():
    doc = {"parcel_id": "9", "doc_type": "DEED OF TRUST", "recorded_date": "2020-01-02", "grantee": "BANK"}
    assert olf.open_mortgage({"parcel_id": "9", "raw": {"rod_docs": [doc]}})["state"] == "open"
    assert olf.open_mortgage({"parcel_id": "8", "raw": {"rod_docs": [doc]}})["state"] == "unknown"
    name_only = {"raw": {"rod_candidates": {"has_mortgage": True}}}
    assert olf.open_mortgage(name_only)["state"] == "unknown"


def test_government_lien_kept_and_expiry_marked():
    row = {"raw": {"sc_dor_tax_lien": {"balance": 100.0, "date_filed": "2014-01-01T00:00:00"}}}
    out = olf.lien_screen(row, T)
    assert out["government_total"] == 100.0 and out["government"][0]["possibly_expired"] is True
    assert out["complete"] is False and out["state"] == "unknown"


def test_memorandum_only_on_own_parcel_and_not_of_trust():
    docs = [{"parcel_id": "9", "doc_type": "MEMORANDUM"}, {"parcel_id": "9", "doc_type": "MEMORANDUM OF TRUST"}]
    assert len(olf.recorded_interest({"parcel_id": "9", "raw": {"rod_docs": docs}})["instruments"]) == 1
    assert olf.recorded_interest({"parcel_id": "7", "raw": {"rod_docs": docs}}) is None


def test_suit_defendant_is_internal_and_gis_attrs_is_not_a_source():
    from foreclosure_scraper.publish_internal import scrub_raw

    row = {"source": "x.court", "owner_name": "DOE JOHN", "defendant": "ROE RICHARD",
           "raw": {"gis_attrs": {"owner_name": "POE PAT"}}}
    assert [e["kind"] for e in olf.owner_record(row)["by_source"]] == ["listing"]
    suit = olf.suit_names(row)
    assert suit["name"] == "ROE RICHARD"
    public, kept = scrub_raw({"owner_record_suit": suit}, internal=True)
    assert public == {} and "owner_record_suit" in kept


def test_no_none_found_when_the_owner_conveyed_after_the_vesting_deed():
    from foreclosure_scraper.owner_lien_fields import open_mortgage
    vest = {"date": "2023-01-05", "type": "DEED", "grantor": "ACME LLC", "grantee": "SAMPLE PAT LEE",
            "book": "10", "page": "20"}
    later = {"date": "2025-06-01", "type": "DEED", "grantor": "SAMPLE PAT LEE", "grantee": "OTHER CHRIS",
             "book": "11", "page": "30"}
    row = {"raw": {"county_deed_ref": {"book": "10", "page": "20"},
                   "rod_candidates": {"instruments": [vest], "mortgage_count": 0}}}
    assert open_mortgage(row)["state"] == "searched_none_found"
    row["raw"]["rod_candidates"]["instruments"] = [later, vest]
    assert open_mortgage(row)["state"] == "unknown"
