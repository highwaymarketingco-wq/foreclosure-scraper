"""New data model (2026-12-22, parent decision): never overwrite a lead's own tax-roll
owner_name with the GIS/parcel record's owner. Keep the parcel record's own owner+mailing
separately in raw['parcel_record_owner'], give raw['owner_mailing'] its own 'name' field
(so a mail-merge addresses the parcel record's owner, not the tax roll), and record a
fact-only raw['owner_of_record_differs'] (same_surname / different_surname / entity) --
this scores nothing yet.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

NOW = datetime(2026, 12, 22, 12, 0, 0)


def _lead(owner_name: str) -> Listing:
    return Listing(source="counties_nc.nc_columbus_tax", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state="NC", county="Columbus", owner_name=owner_name,
                   street_address="1 MAIN ST", first_seen=NOW, last_seen=NOW)


def _resolved(owner: str, mailing: str = "1 MAIN ST SOMEWHERE NC 28000") -> dict:
    return {"owner": owner, "mailing": mailing, "situs": "1 MAIN ST", "parcel_id": "123",
            "mail_state": "NC", "absentee": False, "out_of_state": False, "source": "nc_onemap",
            "_specs": {}, "_value": None, "_distress": {}}


async def _run(li: Listing, res: dict) -> None:
    async def fake_resolve_one(http, target):
        return res
    orig = OM._resolve_one
    OM._resolve_one = fake_resolve_one
    try:
        await OM.enrich_owner_mailing([li], max_concurrency=1)
    finally:
        OM._resolve_one = orig


def test_tax_roll_owner_name_is_never_overwritten():
    li = _lead("THOMPSON WILLIAM HAROLD")
    asyncio.run(_run(li, _resolved("THOMPSON AUDREY LYNN")))
    assert li.owner_name == "THOMPSON WILLIAM HAROLD"


def test_parcel_record_owner_and_owner_mailing_name_field_are_set():
    li = _lead("THOMPSON WILLIAM HAROLD")
    asyncio.run(_run(li, _resolved("THOMPSON AUDREY LYNN")))
    assert li.raw["parcel_record_owner"]["name"] == "THOMPSON AUDREY LYNN"
    assert li.raw["parcel_record_owner"]["mailing"] == "1 MAIN ST SOMEWHERE NC 28000"
    assert li.raw["parcel_record_owner"]["source"] == "nc_onemap"
    assert li.raw["parcel_record_owner"]["as_of"]
    assert li.raw["owner_mailing"]["name"] == "THOMPSON AUDREY LYNN"


def test_owner_of_record_differs_same_surname():
    li = _lead("THOMPSON WILLIAM HAROLD")
    asyncio.run(_run(li, _resolved("THOMPSON AUDREY LYNN")))
    assert li.raw["owner_of_record_differs"]["class"] == "same_surname"


def test_owner_of_record_differs_different_surname():
    li = _lead("SMITH JOHN")
    asyncio.run(_run(li, _resolved("JONES MARY")))
    assert li.raw["owner_of_record_differs"]["class"] == "different_surname"


def test_owner_of_record_differs_entity():
    li = _lead("SMITH JOHN")
    asyncio.run(_run(li, _resolved("SCHOOLFIELD MANAGEMENT COMPANY LP")))
    assert li.raw["owner_of_record_differs"]["class"] == "entity"


def test_owner_of_record_differs_function_directly():
    assert OM.owner_of_record_differs("MCKAIG FRED", "MCKAIG FRED")["class"] == "same_surname"
    assert OM.owner_of_record_differs("TIPTON BOBBY", "JONES MARY")["class"] == "different_surname"
    assert OM.owner_of_record_differs("SMITH JOHN", "GRANDVIEW BAPTIST CHURCH")["class"] == "entity"
    assert OM.owner_of_record_differs(None, "SMITH JOHN") is None
    assert OM.owner_of_record_differs("SMITH JOHN", None) is None


def test_owner_of_record_differs_entity_without_corporate_suffix():
    """2026-12-22 parent follow-up on the Burke scale-up: a plain business
    name with no LLC/Inc/Corp suffix ("SMITH CONTRACTING SERVICES") must
    still classify as 'entity', not fall through to surname comparison."""
    assert OM.owner_of_record_differs(
        "STANSELL WILLIAM A", "SMITH CONTRACTING SERVICES")["class"] == "entity"
    assert OM.owner_of_record_differs(
        "JONES MARY", "RIVERSIDE HOLDINGS")["class"] == "entity"


def test_owner_of_record_differs_government():
    """A government body on either side gets its own class, not lumped into
    'entity' -- the live example was Burke's 'UNITED STATES OF AMERICA'."""
    assert OM.owner_of_record_differs(
        "UNITED STATES OF AMERICA", "ROBERTSON CHUCK")["class"] == "government"
    assert OM.owner_of_record_differs(
        "SMITH JOHN", "CITY OF MORGANTON")["class"] == "government"
    assert OM.owner_of_record_differs(
        "SMITH JOHN", "BURKE COUNTY")["class"] == "government"


def test_parcel_record_owner_carries_sale_date_when_given():
    li = _lead("THOMPSON WILLIAM HAROLD")
    res = _resolved("THOMPSON AUDREY LYNN")
    res["_distress"] = {"last_sale_date": "2026-03-01", "deed_ref": "1234/567"}
    asyncio.run(_run(li, res))
    assert li.raw["parcel_record_owner"]["last_sale_date"] == "2026-03-01"
    assert li.raw["parcel_record_owner"]["deed_ref"] == "1234/567"


def test_parcel_record_owner_omits_sale_date_when_absent():
    li = _lead("THOMPSON WILLIAM HAROLD")
    asyncio.run(_run(li, _resolved("THOMPSON AUDREY LYNN")))
    assert "last_sale_date" not in li.raw["parcel_record_owner"]
    assert "deed_ref" not in li.raw["parcel_record_owner"]
