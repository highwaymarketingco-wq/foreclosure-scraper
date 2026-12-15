"""Layers added to the config-driven ArcGIS distress reader by the 2026-09-21 county-breadth
research (docs/county_breadth_research_2026-09-21.md).

Offline: the response shape is mocked from a live row (field names and value shapes are the
real ones, the case data is invented). The two things worth pinning are that the server-side
filter really isolates STRUCTURE distress out of a code-case file, and that only the
requested, non-PII fields ever go on the wire.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

import foreclosure_scraper.scrapers.counties_generic.arcgis_distress_layers as M
from foreclosure_scraper.models import ListingType

COLUMBIA = "columbia_code_vacant_boarded"
COLUMBIA_DEMO = "columbia_code_demolition"


def _lay(slug):
    return next(x for x in M.LAYERS if x.slug == slug)


def _resp(body, status=200):
    r = MagicMock()
    r.status_code = status
    r.json = MagicMock(return_value=body)
    return r


def _client(handler):
    @asynccontextmanager
    async def _cm(*a, **kw):
        stub = MagicMock()
        stub.get = handler
        yield stub
    return _cm


def test_columbia_layer_is_registered_with_a_structure_only_filter():
    lay = _lay(COLUMBIA)
    assert (lay.state, lay.county) == ("SC", "Richland")
    assert lay.listing_type == ListingType.DISTRESSED and lay.process == "code_enforcement"
    assert lay.url.endswith("/CodeViolationProperty/FeatureServer/0")
    # only the two OPEN case states, and only structure-level problems
    assert "CaseStatus IN ('In Violation','Open')" in lay.where
    for frag in ("%Boarded Building%", "Vacant Building%"):
        assert frag in lay.where
    # 2026-11-17 (round 14): Demolition cases are peeled into columbia_code_demolition
    # below (condemned=True there) -- this layer's own where= now excludes them so the
    # two never double-fetch the same case.
    assert "NOT LIKE '%Demolition%'" in lay.where
    assert lay.condemned is False
    # a yard, parking or roll-cart case must not be able to slip through the filter text
    for noise in ("Vacant Lot", "Roll Cart", "Parking", "Vehicle"):
        assert noise not in lay.where


def test_columbia_demolition_layer_is_registered_as_condemned():
    # 2026-11-17 (round 14, vacant_structure "no source known" breadth pass): Richland's
    # own Demolition Problem category, split off columbia_code_vacant_boarded above --
    # same service/layer, mutually exclusive where=, matching rockhill_code_demolition/
    # durham_unsafe_building's established condemned=True+vacancy=True precedent.
    lay = _lay(COLUMBIA_DEMO)
    assert (lay.state, lay.county) == ("SC", "Richland")
    assert lay.url == _lay(COLUMBIA).url  # same service as the sibling entry
    assert lay.condemned is True and lay.vacancy is True
    assert "CaseStatus IN ('In Violation','Open')" in lay.where
    assert "Problem LIKE '%Demolition%'" in lay.where
    # the sibling entry's exclusions must not leak back into this one
    for noise in ("Boarded Building", "Vacant Building"):
        assert noise not in lay.where


def test_columbia_requests_only_case_fields_and_no_wildcard():
    lay = _lay(COLUMBIA)
    assert "*" not in lay.fields
    # 2026-12-06 (d0bb9b7a): the service was re-published behind the ArcGIS World
    # Geocoding pipeline, which pushed the original data columns behind a USER_
    # prefix -- live-verified via the service's own field-list endpoint.
    assert set(lay.fields) == {"USER_CaseNum", "USER_OpenedDate", "USER_Problem",
                               "USER_CaseStatus", "USER_ADDRESS"}


def test_columbia_row_becomes_an_address_only_lead():
    lay = _lay(COLUMBIA)
    li = M._to_listing({"USER_CaseNum": "VBR-2022-0113", "USER_OpenedDate": 1603843200000,
                        "USER_Problem": "Residential Boarded Building",
                        "USER_CaseStatus": "In Violation",
                        "USER_ADDRESS": "1020  TREE St"}, lay)
    assert li is not None
    assert (li.state, li.county) == ("SC", "Richland")
    assert li.street_address == "1020  TREE St"
    assert li.parcel_id is None and li.owner_name is None       # the layer has neither
    assert li.foreclosure_process == "code_enforcement"
    assert "Residential Boarded Building" in li.description


def test_columbia_row_without_an_address_is_dropped():
    lay = _lay(COLUMBIA)
    assert M._to_listing({"USER_CaseNum": "X", "USER_Problem": "Residential Demolition",
                          "USER_ADDRESS": "  "}, lay) is None


def test_columbia_query_carries_the_filter_and_the_explicit_field_list(monkeypatch):
    # 2026-11-17 (round 14): columbia_code_vacant_boarded and columbia_code_demolition
    # now share this one host/service (CodeViolationProperty), so the mock must keep
    # every call's params keyed by its own where= rather than overwriting a single
    # dict -- a URL-substring match alone can no longer tell the two layers apart.
    seen_by_where = {}

    async def get(url, **kw):
        if "CodeViolationProperty" in url:
            seen_by_where[kw["params"]["where"]] = kw["params"]
        return _resp({"features": []})

    monkeypatch.setattr(M, "client", _client(get))
    asyncio.run(M.ArcgisDistressLayers().fetch())
    for lay in (_lay(COLUMBIA), _lay(COLUMBIA_DEMO)):
        seen = seen_by_where[lay.where]
        assert seen["where"] == lay.where
        assert seen["outFields"] == ",".join(lay.fields)
        assert seen["returnGeometry"] == "false"


# ----------------------------------------------------------------------------- Greenville
GREENVILLE = "greenville_unpaid_tax_parcels"


_GREENVILLE_DISABLED_REASON = (
    "greenville_unpaid_tax_parcels DISABLED 2026-12-06 (aa623617): its unpaid-bill filter "
    "stopped discriminating delinquency during SC's Oct-mid-Jan tax season (92% of the whole "
    "county matched, not a delinquent subset). The Layer entry is commented out, so this "
    "layer no longer exists in M.LAYERS. Re-skip once re-enabled with a real prior-year-only "
    "predicate.")


@pytest.mark.skip(reason=_GREENVILLE_DISABLED_REASON)
def test_greenville_layer_targets_the_moved_service_and_only_unpaid_bills():
    lay = _lay(GREENVILLE)
    assert (lay.state, lay.county) == ("SC", "Greenville")
    # the GreenvilleJS/Map_Layers_JS service is gone; the replacement is arcgis3/.../GreenvilleNJ
    assert "/arcgis3/rest/services/GreenvilleNJ/QueryLayers/MapServer/0" in lay.url
    assert "GreenvilleJS" not in lay.url
    assert lay.where == "TOTTAX > 0 AND PAIDDATE IS NULL"
    assert lay.listing_type == ListingType.TAX_LIEN and lay.process == "tax"
    # the slug must carry "tax": enrichment_tax_owed's generic scan is gated on it
    assert "tax" in lay.slug


@pytest.mark.skip(reason=_GREENVILLE_DISABLED_REASON)
def test_greenville_never_maps_the_owner_mailing_city_onto_the_property():
    """STREET/CITY/STATE/ZIP5 on this layer are the OWNER's mailing address. Mapping CITY
    as the property city would put the owner's home town on every absentee's property."""
    lay = _lay(GREENVILLE)
    assert lay.city is None and lay.zip_ is None
    assert "DESCR" not in lay.fields
    # 2026-10-07: the mailing columns ARE requested now, but only as the declared
    # mailing_parts: they feed raw["owner_mailing"] and never the property-shaped
    # raw["arcgis_distress"] block or the Listing's own city/zip.
    mail = {"STREET", "CITY", "STATE", "ZIP5"}
    assert mail & set(lay.fields) <= set(lay.mailing_parts) | {lay.mail_state}
    li = M._to_listing({"PIN": "0000000000001", "OWNAM1": "SAMPLE OWNER", "STRNUM": "2",
                        "LOCATE": "TEST", "STRTYP": "CT", "TAXMKTVAL": 1000, "TOTTAX": 10.0,
                        "STREET": "9 MAIL RD", "CITY": "ELSEWHERE", "STATE": "FL",
                        "ZIP5": "33000"}, lay)
    assert li.city is None and li.zip_code is None
    assert not (mail & set(li.raw["arcgis_distress"]))
    om = li.raw["owner_mailing"]
    assert om["mailing"] == "9 MAIL RD ELSEWHERE FL 33000"
    assert om["out_of_state"] is True and om["absentee"] is True


@pytest.mark.skip(reason=_GREENVILLE_DISABLED_REASON)
def test_greenville_row_carries_owner_situs_parcel_value_and_the_bill():
    lay = _lay(GREENVILLE)
    li = M._to_listing({"PIN": "0006010103600", "OWNAM1": "TESTOWNER HOLDINGS LLC",
                        "OWNAM2": None, "STRNUM": "2", "STRPRE": "", "LOCATE": "EDGE",
                        "STRTYP": "CT", "STRSUF": None, "TAXMKTVAL": 293010,
                        "TOTTAX": 7013.5, "ACCTNO": "202500019441577001",
                        "PROPTYPE": "RESIDENTIAL"}, lay)
    assert li.parcel_id == "0006010103600"
    assert li.street_address == "2 EDGE CT"
    assert li.owner_name == "TESTOWNER HOLDINGS LLC"
    assert li.tax_value == 293010.0
    blk = li.raw["arcgis_distress"]
    assert blk["amount_owed"] == 7013.5            # the key enrichment_tax_owed scans
    assert blk["TOTTAX"] == 7013.5 and blk["ACCTNO"].startswith("2025")


def test_amount_owed_is_only_written_when_the_layer_declares_an_amount_field():
    columbia = _lay(COLUMBIA)
    assert columbia.amount is None
    li = M._to_listing({"USER_CaseNum": "X", "USER_Problem": "Residential Demolition",
                        "USER_ADDRESS": "1 MAIN ST"}, columbia)
    assert "amount_owed" not in li.raw["arcgis_distress"]


@pytest.mark.skip(reason=_GREENVILLE_DISABLED_REASON)
def test_a_blank_or_zero_greenville_bill_is_not_an_amount():
    gv = _lay(GREENVILLE)
    li2 = M._to_listing({"PIN": "1", "OWNAM1": "X", "TOTTAX": 0, "STRNUM": "1",
                         "LOCATE": "A"}, gv)
    assert "amount_owed" not in li2.raw["arcgis_distress"]


def test_every_declared_amount_field_is_actually_requested():
    for lay in M.LAYERS:
        if lay.amount:
            assert lay.amount in lay.fields, f"{lay.slug} declares amount but never requests it"


def test_a_dead_greenville_host_does_not_sink_the_other_layers(monkeypatch):
    """gcgis.org already moved this service once. It is on the tolerate list, so a
    connection failure there must cost only its own rows, not all the others'."""
    import asyncio as aio

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(aio, "sleep", no_sleep)

    async def get(url, **kw):
        if "gcgis.org" in url:
            raise ConnectionError("Service not found")
        return _resp({"features": []})

    monkeypatch.setattr(M, "client", _client(get))
    asyncio.run(M.ArcgisDistressLayers().fetch())      # must not raise PartialHarvest
