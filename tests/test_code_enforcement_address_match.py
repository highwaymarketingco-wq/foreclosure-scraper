"""A code-enforcement tag must rest on the city's record being for THIS address (same house
number, every street-name word), never on the search keyword alone.

2026-12-21: the keyword for "626 QUEEN CHARLOTTE'S CT" is "CHARLOTTE", which every Charlotte
address contains; a row without coordinates would have been tagged with a stranger's case.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest

from foreclosure_scraper import enrichment_code_enforcement as E
from foreclosure_scraper.models import Listing


def _li(addr, lat=None, lon=None):
    return Listing(source="test", source_url="https://example.test/x", state="NC",
                   county="Mecklenburg", city="Charlotte", street_address=addr,
                   latitude=lat, longitude=lon, raw={})


def _feat(addr):
    return {"attributes": {"FullAddress": addr, "CaseType": "Housing", "CaseStatus": "Open",
                           "DateCreated": "2026-12-01"},
            "geometry": {"x": -80.84, "y": 35.22}}


class _Resp:
    status_code = 200

    def __init__(self, feats):
        self._feats = feats

    def json(self):
        return {"features": self._feats}


def _run(li, feats, monkeypatch, severe_feats=()):
    class _Client:
        async def get(self, url, **kw):
            return _Resp(list(severe_feats) if "OrderstoDemolish" in url else list(feats))

    @contextlib.asynccontextmanager
    async def fake_client(**kw):
        yield _Client()
    monkeypatch.setattr(E, "client", fake_client)
    asyncio.run(E.enrich_with_code_enforcement([li]))
    return li.raw.get("code_enforcement")


CFG = E.CITY_ENDPOINTS["Charlotte"]


@pytest.mark.parametrize("row,rec,ok", [
    ("626 QUEEN CHARLOTTE'S CT", "626 QUEEN CHARLOTTE'S CT CHARLOTTE, NC 28211", True),
    ("626 QUEEN CHARLOTTE'S CT", "626 MAIN ST CHARLOTTE, NC 28211", False),
    ("626 QUEEN CHARLOTTE'S CT", "900 QUEEN CHARLOTTE'S CT CHARLOTTE, NC", False),
    ("6700 South Blvd", "6700 SOUTH BV CHARLOTTE, NC 28217", True),
    ("6700 South Blvd", "6543 SOUTH BV CHARLOTTE, NC 28217", False),
    ("6700 South Blvd", "6700 EAST BV CHARLOTTE, NC 28217", False),
    ("3830 BROWNE'S FERRY RD", "3830 BROWNES FERRY RD CHARLOTTE, NC", True),
    ("232 Pangle Drive Apt 4", "232 PANGLE DR CHARLOTTE, NC", True),
    ("PANGLE DRIVE", "232 PANGLE DR CHARLOTTE, NC", False),
])
def test_address_match(row, rec, ok):
    assert E._address_match(_li(row), _feat(rec), CFG) is ok


def test_place_name_keyword_without_coordinates_is_not_tagged(monkeypatch):
    li = _li("626 QUEEN CHARLOTTE'S CT")                      # no coordinates
    strangers = [_feat(f"{100 + i} MAIN ST CHARLOTTE, NC 28202") for i in range(E._RESULT_CAP)]
    assert _run(li, strangers, monkeypatch) is None           # neither tagged nor cleared
    assert E.UNANSWERED_REASONS[id(li)] == "too many results for keyword"


def test_place_name_keyword_tags_only_its_own_address(monkeypatch):
    li = _li("626 QUEEN CHARLOTTE'S CT")
    feats = [_feat("100 MAIN ST CHARLOTTE, NC"), _feat("626 QUEEN CHARLOTTE'S CT CHARLOTTE, NC")]
    ce = _run(li, feats, monkeypatch)
    assert ce["has_open"] is True and ce["total_violations"] == 1


def test_direction_named_street(monkeypatch):
    hit = _li("6700 South Blvd")
    assert _run(hit, [_feat("6700 SOUTH BV CHARLOTTE, NC 28217")], monkeypatch)["has_open"] is True
    miss = _li("6700 South Blvd")
    ce = _run(miss, [_feat("6543 SOUTH BV CHARLOTTE, NC 28217")], monkeypatch)
    assert ce["has_open"] is False                            # short, complete reply: a real negative


def test_nearby_case_at_another_number_is_not_tagged_even_with_coordinates(monkeypatch):
    li = _li("230 PANGLE DRIVE", lat=35.22, lon=-80.84)       # same spot as the record
    ce = _run(li, [_feat("232 PANGLE DR CHARLOTTE, NC")], monkeypatch)
    assert ce["has_open"] is False


def test_row_without_house_number_is_unanswerable(monkeypatch):
    li = _li("RANDOLPH ST")
    assert _run(li, [_feat("1010 RANDOLPH ST CHARLOTTE, NC")], monkeypatch) is None
    assert E.UNANSWERED_REASONS[id(li)] == "no house number"


def test_demolition_order_needs_the_same_address(monkeypatch):
    li = _li("626 QUEEN CHARLOTTE'S CT")
    _run(li, [], monkeypatch, severe_feats=[_feat("100 MAIN ST CHARLOTTE, NC")])
    assert not li.raw.get("condemned")


def test_query_asks_for_the_house_number_not_the_whole_street():
    """The street word alone returns the whole street; the right house can sit past the first
    rows of a capped reply. 2026-12-21: 88 Charlotte addresses with a real open case were
    answered "too many results"."""
    seen = []

    class _C:
        async def get(self, url, params=None, timeout=None):
            seen.append(params["where"])
            return _Resp([])

    asyncio.run(E._fetch_violations_for_listing(_C(), _li("621 S SUMMIT AV"),
                                                E.CITY_ENDPOINTS["Charlotte"]))
    assert seen == ["FullAddress LIKE '621%' AND UPPER(FullAddress) LIKE '%SUMMIT%'"]
    seen.clear()
    asyncio.run(E._fetch_violations_for_listing(_C(), _li("SUMMIT AV"),
                                                E.CITY_ENDPOINTS["Charlotte"]))
    assert seen == ["UPPER(FullAddress) LIKE '%SUMMIT%'"]
