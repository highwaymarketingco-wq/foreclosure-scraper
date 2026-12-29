"""Regressions for the measured call errors (2026-12-29). Invented names and addresses only."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import apply_call_errors as A  # noqa: E402
from foreclosure_scraper import distress_score as D  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.scrapers.counties_nc.nc_heir_estate_parcels import _heir_names  # noqa: E402
from foreclosure_scraper.tax_binding import verified_tax_owed  # noqa: E402
from foreclosure_scraper.validation import validate  # noqa: E402

TODAY = date(2026, 12, 29)


def _li(owner="SAMPLE PAT LIFE ESTATE", **kw) -> Listing:
    raw = kw.pop("raw", None)
    if raw is None:
        raw = {"heir_estate": {"owner_of_record": owner, "match": "life_estate", "life_estate": True},
               "relationship_signal": {"kind": "probate", "keyword": "heir_estate_owner_of_record"}}
    return Listing(source="counties_nc.nc_heir_estate_parcels", source_url="https://example.com/x",
                   listing_type=kw.pop("listing_type", "estate_lead"), state="NC", county="Wake",
                   owner_name=owner, parcel_id="1234567890", raw=raw, **kw)


def _signals(li):
    return {s[0] for s in D._collect(li, None, TODAY).signals}


def test_a_life_estate_is_not_a_death():
    assert D.life_estate_only(_li())
    assert not _signals(_li()) & {"estate_lead", "probate_deed"}
    assert D._collect(_li(), None, TODAY).life_tenant


def test_heirs_wording_beside_a_life_estate_is_still_a_death():
    li = _li("SAMPLE PAT HEIRS; SAMPLE LEE LIFE ESTATE")
    assert not D.life_estate_only(li)
    assert "estate_lead" in _signals(li)


def test_heir_names_one_entry_per_person():
    got = {(h["name"], h["role"]) for h in _heir_names([
        "SAMPLE ADELL;SAMPLE (HEIRS) MORGAN", "EXAMPLE LEE(Heirs Of) & JO M",
        "THE ESTATE OF PAT PLACEHOLDER", "DOE JANIE HEIRS OF% ROE", "ROE KIM 'LT'",
        "POE ADA ESTATE; C/O POE KEITH"])}
    assert got == {
        ("SAMPLE ADELL", "other"), ("SAMPLE MORGAN", "decedent"), ("EXAMPLE LEE", "decedent"),
        ("JO M", "other"), ("PAT PLACEHOLDER", "decedent"), ("DOE JANIE", "decedent"),
        ("ROE", "care_of"), ("ROE KIM", "life_tenant"), ("POE ADA", "decedent"),
        ("POE KEITH", "care_of")}


def test_placeholder_house_number_becomes_a_road_note():
    li = _li(street_address="99999 INVENTED HOLLOW RD")
    validate([li])
    assert li.street_address is None
    assert li.raw["situs_road_only"]["road"] == "INVENTED HOLLOW RD"


def test_county_late_balance_shape_is_read():
    row = {"parcel_id": "1234567890"}
    rec = {"evidence": {"tax_parcel_row_own": True, "late_years_owed": {"2024": 10.0, "2025": 20.0},
                        "total_late_balance": 30.0}}
    got = verified_tax_owed(row, rec)
    assert (got["balance"], got["years_delinquent"]) == (30.0, 2)


def test_unverified_heir_balance_is_labelled_one_bill():
    row = {"source": "counties_nc.nc_heir_estate_parcels", "source_url": "https://example.com/x",
           "listing_type": "estate_lead", "state": "NC", "county": "Wake", "parcel_id": "1234567890",
           "raw": {"heir_estate": {"owner_of_record": "SAMPLE PAT HEIRS"},
                   "tax_owed": {"balance": 50.0, "kind": "delinquent_tax", "basis": "own_record",
                                "year": 2025}}}
    assert A.fix_tax(row, TODAY) == "tax: labelled one bill, not verified"
    assert row["raw"]["tax_owed"]["balance_basis"] == "one_bill_unverified"


def test_value_page_replaces_and_layer_only_marks():
    base = {"market_value": 100000.0, "raw": {}}
    row = {**base, "raw": {}}
    A.fix_value(row, {"value": 40000.0, "kind": "layer"}, TODAY)
    assert row["market_value"] == 100000.0 and row["raw"]["value_check"]["status"] == "unverified"
    row = {**base, "source": "x", "source_url": "https://example.com/x", "state": "NC",
           "county": "Wake", "listing_type": "estate_lead", "raw": {}}
    A.fix_value(row, {"value": 40000.0, "kind": "bill"}, TODAY)
    assert row["market_value"] == 40000.0
    assert row["raw"]["value_check"]["board_value_was"] == 100000.0


def test_only_the_rolls_own_deed_date_is_cleared():
    row = {"state": "SC", "county": "Aiken", "listing_type": "estate_lead", "parcel_id": "1-2",
           "sale_date": "2021-03-04T00:00:00", "raw": {"heir_estate": {}}}
    assert A.fix_sale_date(dict(row, raw={}), {("Aiken", "1-2"): "2019-01-01"}) is None
    assert A.fix_sale_date(row, {("Aiken", "1-2"): "2021-03-04"})
    assert row["sale_date"] is None and row["raw"]["heir_estate"]["last_deed_date"] == "2021-03-04"


def test_plan_write_and_undo_round_trip(tmp_path, monkeypatch):
    """By id with a dedupe_key check, on a throwaway board database."""
    from foreclosure_scraper import board_db, web_artifact
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    monkeypatch.setattr(board_db, "routes", lambda d: True)
    li = _li(street_address="99999 INVENTED HOLLOW RD",
             raw={"owner_phone": {"phone": "(919) 555-0100", "source": "ncsbe_voter",
                                  "match": "name+county-unique"}})
    board_db.append_new_rows([li], {})
    con = board_db.connect_ro()
    lid, key, doc = con.execute("select id,dedupe_key,doc from listings").fetchone()
    import copy
    import json
    old = json.loads(doc)
    new = copy.deepcopy(old)
    A.fix_road(new)
    new["raw"]["owner_phone"]["do_not_dial"] = True
    e = A.entry(lid, key, old, new, ["x"])
    A.write([e], undo=False, docs=docs, note="t")
    after = json.loads(con.execute("select doc from listings where id=?", (lid,)).fetchone()[0])
    assert after.get("street_address") is None and after["raw"]["owner_phone"]["do_not_dial"]
    A.write([e], undo=True, docs=docs, note="t")
    back = json.loads(con.execute("select doc from listings where id=?", (lid,)).fetchone()[0])
    assert back["street_address"] == old["street_address"]
    assert back["raw"] == old["raw"]


def test_the_bills_real_value_is_read_not_its_total():
    page = ("<p>Real Value:</p><p>$84,000.00</p><p>Exempt Value:</p><p>$42,000.00</p>"
            "<p>Total Value:</p><p>$42,000.00</p>")
    assert A.bill_real_value(page) == 84000.0


def test_html_entities_do_not_split_a_name():
    got = _heir_names(["SAMPLE PAT &amp; LEE HEIRS"])
    assert [h["name"] for h in got] == ["SAMPLE PAT & LEE"]


def test_a_page_total_on_a_row_marks_nothing(tmp_path, monkeypatch):
    """A tax page's "Value" is net of exemptions: no county read, no mark."""
    import json
    import sqlite3
    row = {"market_value": 100000.0, "parcel_id": "1234567890", "state": "NC", "county": "Buncombe",
           "raw": {"verification": [{"signal": "tax_lien", "evidence": {
               "url": "https://tax.buncombenc.gov/parcel/details/1234567890",
               "value_county": 40000.0}}]}}
    db = tmp_path / "b.db"
    con = sqlite3.connect(db)
    con.execute("create table listings(id integer primary key, dedupe_key text, doc text)")
    con.execute("insert into listings values(1,'k',?)", (json.dumps(row),))
    con.commit()
    monkeypatch.setattr(A, "_ro", lambda root: sqlite3.connect(db))
    plan, counts = A.build(tmp_path, TODAY, ("value",), None, lambda hot: {})
    assert not plan and not any(k.startswith("value: marked") for k in counts)


def test_the_probate_verifier_reads_role_decedent_as_the_person_who_died():
    from foreclosure_scraper.verification.verifiers import probate_heir_buncombe as ph
    row = {"state": "NC", "county": "Buncombe", "listing_type": "estate_lead",
           "raw": {"heir_estate": {"owner_of_record": "SAMPLE MORGAN", "heir_names": [
               {"name": "PLACEHOLDER ADELL", "role": "other", "raw": "PLACEHOLDER ADELL"},
               {"name": "SAMPLE MORGAN", "role": "decedent", "raw": "SAMPLE MORGAN"}]}}}
    dec = ph.decedent_of(row)
    assert (dec["field"], dec["raw"]) == ("heir_estate.heir_names", "SAMPLE MORGAN")
    assert not ph.roll_only_without_death_word(row)
    groups = [g for g, _p, _c in ph.named_parties(row, dec["persons"][0])]
    assert groups == ["co_owner_named", "decedent_named"]
