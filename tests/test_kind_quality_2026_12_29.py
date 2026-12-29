"""R46 / R50: property kind from the county's own record, and the causes behind quality flags."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from foreclosure_scraper import enrichment_board_qa as QA
from foreclosure_scraper import kind_evidence as KE
from foreclosure_scraper.enrichment_property_kind import enrich_property_kind
from foreclosure_scraper.models import Listing, ListingType, PropertyKind as K

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

OK = {"class_ok": True, "zero_ok": True, "as_of": "2026-12-01"}
FLAT = {"class_ok": False, "zero_ok": False, "as_of": "2026-12-01"}


@pytest.mark.parametrize("text,kind", [
    ("VACANT RESIDENTIAL", K.LAND), ("Residential Subdivision Undeveloped Lot", K.LAND),
    ("Vacant Commercial", K.COMMERCIAL), ("91.00-Vacant SF Res", K.LAND),
    ("1.01-SFD Dwelling", K.SINGLE_FAMILY), ("SINGLE FAMILY RES", K.SINGLE_FAMILY),
    ("MANUFACTURED HOME DW", K.MOBILE), ("MH SUBDIV", None), ("OCCUPIED RURAL", None),
    ("CONDOMINIUM/TOWNHOUSE", None), ("Non-Dwelling Improve", None),
    ("Single Family Residential - Common", None), ("AGRICULTURAL", None), ("3", None), (None, None)])
def test_land_use_to_kind(text, kind):
    assert KE.land_use_to_kind(text) == kind


def test_decide_unknown_never_guesses():
    d = KE.decide_unknown
    assert d({}, {"land_use": "VACANT"}, OK) == (K.LAND, "county_land_use")
    # a county whose classes never tell vacant from built proves neither
    assert d({}, {"land_use": "SINGLE FAMILY RESIDENTIAL"}, FLAT)[0] == K.UNKNOWN
    assert d({}, {"land_use": "Vacant"}, FLAT)[0] == K.UNKNOWN
    assert d({}, {"improvement_value": 0}, OK) == (K.LAND, "county_improvement_zero")
    assert d({}, {"improvement_value": 0}, FLAT)[0] == K.UNKNOWN
    assert d({}, {"improvement_value": 90000}, OK)[1].endswith("type_not_published")
    assert d({"bedrooms": 3}, {"land_use": "VACANT"}, OK)[0] == K.UNKNOWN
    assert d({}, None, OK) == (K.UNKNOWN, "unknown:no_county_record_held")


def test_resolve_conflict():
    r = KE.resolve_conflict
    land = {"property_kind": "land", "land_use": "Single Family Res", "source": "x.y"}
    assert r(land, None, OK)[0] == "single_family"
    assert r(land, None, FLAT)[0] == "unknown"
    assert r(land, {"improvement_value": 0}, OK) == ("land", "Single Family Res", "")
    sfr = {"property_kind": "single_family", "land_use": "Vacant", "source": "x.y"}
    assert r(sfr, None, OK)[0] == "land"
    assert r({**sfr, "living_sqft": 1400, "bedrooms": 3}, None, OK) == ("single_family", "Vacant", "")
    # the row's class came from another parcel's record
    assert r(sfr, {"land_use": "Single Family Res"}, OK) == (
        "single_family", "Single Family Res", "county_record_of_own_parcel")


def _li(**kw):
    now = datetime(2026, 12, 1)
    base = dict(source="counties_nc.x_tax", source_url="https://x/1", listing_type=ListingType.TAX_SALE,
                property_kind=K.UNKNOWN, state="NC", county="Stokes", street_address=None,
                acreage=2.0, living_sqft=None, first_seen=now, last_seen=now, raw={})
    base.update(kw)
    return Listing(**base)


def test_missing_building_size_no_longer_means_land():
    li = _li(land_use="Single Family Res")
    enrich_property_kind([li])
    assert li.property_kind == K.UNKNOWN
    assert li.raw["property_kind_basis"].startswith("unknown:")
    held = _li(land_use=None, raw={"property_kind_basis": "unknown:county_class_not_decisive"})
    enrich_property_kind([held])
    assert held.property_kind == K.UNKNOWN
    bare = _li(land_use=None)
    enrich_property_kind([bare])
    assert bare.property_kind == K.LAND


def _ns(**kw):
    base = dict(street_address="104 Main St", county="Polk", state="NC", parcel_id=None, zip_code=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_dup_address_needs_a_house_number_and_one_parcel():
    def n(*rows):
        return len(QA.dup_address_members(list(rows))[0])
    assert n(_ns(), _ns()) == 2
    assert n(_ns(parcel_id="1"), _ns()) == 2
    assert n(_ns(parcel_id="1"), _ns(parcel_id="2")) == 0
    assert n(_ns(zip_code="28756"), _ns(zip_code="28782")) == 0
    assert n(_ns(street_address="Main St"), _ns(street_address="Main St")) == 0
    assert n(_ns(street_address=""), _ns(street_address="")) == 0


def test_own_parcel_record_clears_the_flags(monkeypatch):
    rec = {"market_value": 50000, "owner": "SMITH JOHN A"}
    monkeypatch.setattr(QA, "own_parcel_record", lambda *a, **k: rec)
    li = SimpleNamespace(county="Polk", state="NC", parcel_id="1", market_value=50000.0,
                         owner_name="John Smith")
    assert QA.own_parcel_confirms_value(li, {})
    assert QA.owner_confirmed_by_own_parcel(li, {})
    li.market_value = 90000.0
    assert not QA.own_parcel_confirms_value(li, {})
    assert not QA.owner_confirmed_by_own_parcel(li, {})


def test_a_point_query_parcel_id_confirms_nothing():
    assert KE.own_parcel_record("Polk", "1", "NC", {"parcel_from_geo": {"source": "x"}}) is None


def test_plan_holds_the_value_priced_on_the_old_kind(monkeypatch):
    import apply_kind_quality as A
    monkeypatch.setattr(KE, "own_parcel_record", lambda *a, **k: {"land_use": "VACANT"})
    monkeypatch.setattr(KE, "county_stats", lambda *a: OK)
    row = {"property_kind": "unknown", "county": "Polk", "state": "NC", "parcel_id": "1",
           "raw": {"calc": {"arv_expected": 90000, "arv_confidence": "HIGH"}, "qa_flags": ["dup_address"]}}
    p = A.plan_row(row, False, A.Counter())
    assert p["set"] == {"property_kind": "land"}
    assert p["raw"]["calc"]["value_hold"] and p["raw"]["qa_flags"] == []
    assert p["raw"]["property_kind_basis"] == "county_land_use"
    assert A.held({**row["raw"], **p["raw"]}) == "kind changed"
    assert row["raw"]["qa_flags"] == ["dup_address"]


@pytest.mark.parametrize("a,b,comparable", [
    ("0412-33-1001", "0412-33-2002", True), ("1234567", "7654321", True),
    ("1234", "001234", False), ("1234", "1234.000", False), ("R1234", "1234", False),
    ("12340", "01234", False), ("R1234", "M1234", False), ("0412-33-1001", "88123", False)])
def test_parcel_ids_comparable(a, b, comparable):
    assert QA.parcel_ids_comparable(a, b) is comparable


def test_dup_address_kept_for_one_owner_with_ids_that_cannot_be_compared():
    def n(a, b):
        return len(QA.dup_address_members([_ns(**a), _ns(**b)])[0])
    me, other = "Testperson Alpha", "Sampleholder Beta"
    assert n({"parcel_id": "1234", "owner_name": me}, {"parcel_id": "001234", "owner_name": me}) == 2
    assert n({"parcel_id": "0412-33-1001", "owner_name": me}, {"parcel_id": "88123", "owner_name": me}) == 2
    assert n({"parcel_id": "1001", "owner_name": me}, {"parcel_id": "2002", "owner_name": me}) == 0
    assert n({"parcel_id": "1234", "owner_name": me}, {"parcel_id": "001234", "owner_name": other}) == 0
    assert n({"parcel_id": "1234"}, {"parcel_id": "001234"}) == 0
    assert n({"parcel_id": "1234", "owner_name": me, "zip_code": "28756"},
             {"parcel_id": "001234", "owner_name": me, "zip_code": "28782"}) == 0


def test_undo_restores_only_rows_still_holding_what_was_written(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import nullcontext

    import apply_kind_quality as A
    from foreclosure_scraper import web_artifact

    db = tmp_path / "b.db"
    con = sqlite3.connect(db)
    con.execute("create table listings (id integer primary key, dedupe_key text, doc text)")
    wrote = {"property_kind": "land", "raw": {"qa_flags": []}}
    later = {"property_kind": "condo", "raw": {"qa_flags": []}}
    for i, doc in ((1, wrote), (2, later), (3, wrote)):
        con.execute("insert into listings values (?,?,?)", (i, "k2x" if i == 3 else f"k{i}", json.dumps(doc)))
    con.commit()
    entry = {"old": {"set": {"property_kind": "unknown"}, "raw": {"qa_flags": ["dup_address"], "calc": None}},
             "new": {"set": {"property_kind": "land"}, "raw": {"qa_flags": []}}}
    undo_file = tmp_path / "u.jsonl"
    undo_file.write_text("".join(json.dumps({"id": i, "key": f"k{i}", **entry}) + "\n" for i in (1, 2, 3)))
    wrote_patches = {}
    monkeypatch.setattr(A, "ro", lambda: sqlite3.connect(db))
    monkeypatch.setattr(web_artifact, "board_lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(A, "_write", lambda patches, note: wrote_patches.update(patches))
    A.undo(undo_file)
    assert list(wrote_patches) == [1]
    assert wrote_patches[1]["property_kind"] == "unknown"
