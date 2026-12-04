"""counties_sc.anderson_marriage_license — offline tests against real captured fixtures.

Fixture tests/fixtures/anderson_marriage_license.json.gz: REAL responses captured live 2026-12-04
against acpass.andersoncountysc.org/prbmain.cgi and prbdetail1.cgi -- a genuine Bride-side search
for "Harrison, Norman Eugene" (no match -- Harrison was recorded as the groom), the matching
Groom-side search (real match: license 197700103, spouse "Smith-Giles, Barbara Ann"), that
license's real detail page (real marriage date "2/10/1977"), and a genuine zero-match search
(both sides) for a deliberately nonsense name. No network.
"""
from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path

import pytest

import foreclosure_scraper.scrapers.counties_sc.anderson_marriage_license as M
from foreclosure_scraper.rod.nc_chain import OwnerName, parse_owner

NOW = "2026-12-04T00:00:00+00:00"

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "anderson_marriage_license.json.gz").read_bytes()))
RESP = FIX["responses"]


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    """Replays the captured fixture by (url, QryBrideGroom or qrylicno) -- just enough of
    httpx.AsyncClient's surface for marriage_lookup()/marriage_block()/_fetch_license_date()."""

    def __init__(self, search_key_by_side: dict, detail_key: str | None = None) -> None:
        self._search = search_key_by_side
        self._detail = detail_key

    async def post(self, url, data=None, headers=None):
        side = (data or {}).get("QryBrideGroom")
        return _FakeResponse(RESP[self._search[side]])

    async def get(self, url, params=None):
        return _FakeResponse(RESP[self._detail])


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------

def test_parse_results_reads_license_and_both_names_from_the_real_match_page():
    """A Groom-side search links the GROOM's name (the searched side) and leaves the bride's name
    as plain text -- the opposite of what a naive "link=bride" assumption would expect (module
    docstring point 3: which column is linked flips with the search side)."""
    rows = M._parse_results(RESP["harrison_G"])
    assert ("197700103", "HARRISON, NORMAN EUGENE", "SMITH-GILES, BARBARA ANN") in rows


def test_parse_results_on_a_genuine_zero_match_page_is_empty():
    assert M._parse_results(RESP["nomatch_B"]) == []
    assert M._parse_results(RESP["nomatch_G"]) == []


def test_detail_date_regex_reads_the_real_marriage_date():
    assert M._DATE_RX.search(RESP["detail_197700103"]).group(1).strip() == "2/10/1977"


# ---------------------------------------------------------------------------
# the Bride/Groom radio genuinely restricts which side matches (module docstring point 2)
# ---------------------------------------------------------------------------

def test_a_groom_recorded_name_does_not_appear_in_the_bride_side_search():
    """Harrison was recorded as the GROOM on license 197700103 -- a Bride-side search for his
    name must not surface that license (confirmed live: the two sides are disjoint sets)."""
    rows = M._parse_results(RESP["harrison_B"])
    assert not any(lic == "197700103" for lic, _, _ in rows)


def test_marriage_lookup_issues_both_sides_and_merges_them():
    client = _FakeClient({"B": "harrison_B", "G": "harrison_G"})
    status, rows, who = asyncio.run(M.marriage_lookup("Harrison, Norman Eugene", client))
    assert status == "ok"
    assert who.last == "HARRISON"
    assert ("197700103", "HARRISON, NORMAN EUGENE", "SMITH-GILES, BARBARA ANN") in rows


# ---------------------------------------------------------------------------
# marriage_block: match / no-match, spouse on either side
# ---------------------------------------------------------------------------

def test_a_real_match_recorded_as_groom_identifies_the_bride_as_spouse():
    who = parse_owner("Harrison, Norman Eugene")
    rows = M._parse_results(RESP["harrison_G"]) + M._parse_results(RESP["harrison_B"])
    block = M.marriage_block(rows, who, "2/10/1977", NOW)
    assert block["spouse_name"] == "Smith-Giles, Barbara Ann"
    assert block["license_no"] == "197700103"
    assert block["county_issued"] == "Anderson"
    assert block["match_confidence"] == "high"
    assert block["source"] == "anderson_marriage_license"


def test_no_surviving_candidate_is_none_not_a_false_match():
    who = parse_owner("Zzxqplonk, Nonexistent")
    rows = M._parse_results(RESP["nomatch_B"]) + M._parse_results(RESP["nomatch_G"])
    assert M.marriage_block(rows, who, None, NOW) is None


def test_last_name_only_search_is_medium_confidence():
    who = OwnerName(raw="Harrison", last="HARRISON", first=None, middle=None, entity=False)
    rows = M._parse_results(RESP["harrison_G"])
    block = M.marriage_block(rows, who, None, NOW)
    assert block is not None and block["match_confidence"] == "medium"


# ---------------------------------------------------------------------------
# rules that don't need the fixture (pure logic)
# ---------------------------------------------------------------------------

def test_name_matches_requires_the_last_name_token():
    who = parse_owner("Harrison, Norman")
    assert M._name_matches("HARRISON, NORMAN EUGENE", who)
    assert not M._name_matches("SMITH, NORMAN", who)


def test_entity_owners_are_skipped_not_searched():
    client = _FakeClient({"B": "nomatch_B", "G": "nomatch_G"})
    status, rows, who = asyncio.run(M.marriage_lookup("ABC PROPERTIES LLC", client))
    assert status == "noname" and rows == [] and who is None


def test_no_match_block_shape():
    b = M.no_match_block(NOW)
    assert b == {"status": "no_match", "checked_at": NOW, "source": "anderson_marriage_license"}


# ---------------------------------------------------------------------------
# enrich_anderson_marriage: targeting, skip rules, wiring
# ---------------------------------------------------------------------------

def _listing(**kw):
    base = dict(state="SC", county="Anderson", owner_name="Harrison, Norman Eugene", raw={})
    base.update(kw)
    return __import__("types").SimpleNamespace(**base)


def test_only_targets_anderson_sc_rows_with_a_name_and_no_existing_block():
    """Mirrors enrich_anderson_marriage's own targeting filter: state/county/non-empty-owner-name/
    no-existing-block. An entity owner (e.g. "ABC LLC") is NOT excluded at this stage -- it is
    collected as a target the same as a person owner, and only skipped later, per-row, inside
    marriage_lookup() once parse_owner() reports it as an entity (see test_entity_owners_are_
    skipped_not_searched below) -- same two-stage shape as every sibling marriage module."""
    targets = [
        _listing(),
        _listing(state="NC"),
        _listing(county="Greenville"),
        _listing(owner_name="ABC LLC"),
        _listing(raw={"marriage_license": {"status": "no_match"}}),
        _listing(owner_name=""),
    ]
    eligible = [
        li for li in targets
        if (li.state or "").upper() == "SC"
        and (li.county or "").replace(" County", "").strip() == "Anderson"
        and (li.owner_name or "").strip()
        and not (isinstance(li.raw, dict) and li.raw.get("marriage_license"))
    ]
    assert len(eligible) == 2
    assert {li.owner_name for li in eligible} == {"Harrison, Norman Eugene", "ABC LLC"}


def test_disabled_flag_short_circuits(monkeypatch):
    monkeypatch.setenv("FORECLOSURE_ANDERSON_MARRIAGE", "0")
    stats = asyncio.run(M.enrich_anderson_marriage([_listing()]))
    assert stats["disabled"] is True
