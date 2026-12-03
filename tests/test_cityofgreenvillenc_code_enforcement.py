"""City of Greenville NC (Pitt County) EnerGov self-service Code Case scraper.

The search endpoint (POST .../search/search) answered an unconditional HTTP 500
on every attempt during the build pass (2026-12-03) -- see the module's own
docstring for the full evidence trail (every SearchModule tried, the server's
own default template reflected back unmodified, header variants, a delayed
retry). Unlike the request-body fields (confirmed live off this exact tenant's
GET /search/criteria endpoint and its own compiled Angular bundle -- see
test_body_field_names_match_the_live_criteria_endpoint below), the per-row
fixtures used here are NOT captured from a real response -- none exists yet.
They are built from field names the bundle's own export/download code
references on result rows (`CaseNumber`, `MainAddress`, `ParcelNumber`,
`ContactName`, `CaseTypeName`, `StatusName`, `OpenedDate`, `ClosedDate`) --
evidence-grounded, not a confirmed row shape. Re-validate `build_listing` the
first time the live endpoint returns real rows.
"""
from __future__ import annotations

import asyncio
import os
from datetime import date, timedelta

import pytest

from foreclosure_scraper.models import ListingType, PropertyKind
from foreclosure_scraper.scrapers.counties_nc import cityofgreenvillenc_code_enforcement as mod

SLUG = "counties_nc.cityofgreenvillenc_code_enforcement"


def _s() -> mod.CityOfGreenvilleNcCodeEnforcement:
    return mod.CityOfGreenvilleNcCodeEnforcement()


# ---------------------------------------------------------------------------
# Request body -- CONFIRMED shape (read off the live /search/criteria endpoint
# AND off this tenant's own compiled Angular bundle; see module docstring)
# ---------------------------------------------------------------------------
def test_body_targets_code_case_module_and_sets_date_floor():
    body = _s()._body(page=1, since_iso="2016-12-03")
    assert body["SearchModule"] == mod._MODULE_CODE_CASE == 5
    assert body["FilterModule"] == mod._MODULE_CODE_CASE
    assert body["CodeCaseCriteria"]["OpenedDateFrom"] == "2016-12-03"
    assert body["CodeCaseCriteria"]["PageNumber"] == 1
    assert body["PageNumber"] == 1 and body["PageSize"] == mod._PAGE_SIZE
    # Every other criteria sub-object stays the server's own blank shape (0/0) --
    # a narrowed, single-module query, not a kitchen-sink search.
    assert body["PermitCriteria"] == {"PageNumber": 0, "PageSize": 0}
    assert body["InspectionCriteria"] == {"PageNumber": 0, "PageSize": 0}


def test_body_field_names_match_the_live_criteria_endpoint():
    # These field names are read straight off this tenant's own authoritative
    # SearchCriteriaModel (GET .../search/criteria, confirmed 200 live
    # 2026-12-03) -- not guessed. A rename here would mean this test (and the
    # real request) is using a field the server no longer recognizes.
    body = _s()._body(page=1, since_iso="2020-01-01")
    for top_key in ("Keyword", "ExactMatch", "SearchModule", "FilterModule",
                    "SearchMainAddress", "PlanCriteria", "PermitCriteria",
                    "InspectionCriteria", "CodeCaseCriteria", "RequestCriteria",
                    "PageNumber", "PageSize", "SortBy", "SortAscending"):
        assert top_key in body, top_key
    for cc_key in ("OpenedDateFrom", "PageNumber", "PageSize"):
        assert cc_key in body["CodeCaseCriteria"], cc_key


def test_code_case_module_enum_value_confirmed_from_live_bundle():
    # n[n.All=1]="All";n[n.Permit=2]="Permit";n[n.Plan=3]="Plan";
    # n[n.Inspection=4]="Inspection";n[n.CodeCase=5]="CodeCase";... -- read
    # straight off this tenant's own compiled Angular bundle tonight, not
    # carried over from the Spartanburg sibling's never-confirmed guess.
    assert mod._MODULE_CODE_CASE == 5


# ---------------------------------------------------------------------------
# Response envelope unwrapping -- EntityResults is CONFIRMED (this tenant's own
# bundle references `t.Result.EntityResults` directly); the rest is a
# defensive fallback only.
# ---------------------------------------------------------------------------
def test_unwrap_rows_prefers_the_confirmed_entityresults_key():
    body = {"Result": {"EntityResults": [{"a": 1}, {"a": 2}], "TotalFound": 2}, "Success": True}
    assert mod._unwrap_rows(body) == [{"a": 1}, {"a": 2}]


def test_unwrap_rows_handles_plausible_fallback_shapes():
    assert mod._unwrap_rows({"Result": {"Results": [{"a": 1}]}}) == [{"a": 1}]
    assert mod._unwrap_rows({"Result": [{"a": 1}]}) == [{"a": 1}]
    assert mod._unwrap_rows({"Items": [{"a": 1}]}) == [{"a": 1}]
    assert mod._unwrap_rows({"Data": []}) == []
    assert mod._unwrap_rows({}) == []
    assert mod._unwrap_rows(None) == []  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# build_listing: grouping + the ClosedDate-driven open/closed rule
# ---------------------------------------------------------------------------
MINIMUM_HOUSING_OPEN = {
    "CaseNumber": "CE-2026-00412",
    "MainAddress": "411 EVANS ST",
    "ParcelNumber": "12345-6789",
    "ContactName": "SMITH JANE",
    "CaseTypeName": "CE Minimum Housing Code",
    "StatusName": "Open",
    "OpenedDate": "2026-06-01T00:00:00",
}

JUNK_VEHICLES_OPEN_SAME_PARCEL = dict(
    MINIMUM_HOUSING_OPEN,
    CaseNumber="CE-2026-00500",
    CaseTypeName="CE Junk Vehicles",
    OpenedDate="2026-07-15T00:00:00",
)

CLOSED_CASE = dict(
    MINIMUM_HOUSING_OPEN,
    CaseNumber="CE-2025-00100",
    ClosedDate="2025-08-01T00:00:00",
)

GOV_OWNER_CASE = dict(MINIMUM_HOUSING_OPEN, ContactName="CITY OF GREENVILLE")

ZONING_ONLY_OPEN = dict(
    MINIMUM_HOUSING_OPEN,
    CaseNumber="CE-2026-00700",
    ParcelNumber="99999-0000",
    MainAddress="9 ZONING WAY",
    CaseTypeName="CE Zoning Violation",
)

NO_KEY_CASE = {"ContactName": "NOBODY", "CaseNumber": "CE-0", "CaseTypeName": "CE Nuisance"}


def test_open_minimum_housing_case_builds_a_listing_with_the_right_shape():
    li = mod.build_listing([MINIMUM_HOUSING_OPEN])
    assert li is not None
    assert li.source == mod.CityOfGreenvilleNcCodeEnforcement.slug
    assert li.state == "NC" and li.county == "Pitt"
    # No city= on the Listing itself (see the module's own comment on why --
    # the city name collides with an unrelated SC county name for gap_matrix.py's
    # text-match heuristic); the human-readable description still names it.
    assert "Greenville" in li.description
    assert li.street_address == "411 EVANS ST"
    assert li.parcel_id == "12345-6789"
    assert li.owner_name == "SMITH JANE" and li.defendant == "SMITH JANE"
    assert li.case_number == "CE-2026-00412"
    assert li.sale_date is None
    assert li.listing_type == ListingType.UNKNOWN
    assert li.property_kind == PropertyKind.UNKNOWN
    ce = li.raw["code_enforcement"]
    assert ce["county"] == "Pitt"
    assert ce["has_open"] is True
    assert ce["open_violations"] == 1
    assert ce["violation_types"] == ["CE Minimum Housing Code"]
    assert ce["severe"] is True
    assert ce["vacancy_adjacent"] is True
    assert ce["opened"] == "2026-06-01"
    assert ce["stale_after"] == (date(2026, 6, 1) + timedelta(days=365)).isoformat()
    assert li.raw["distressed"] is True


def test_two_open_cases_at_the_same_parcel_fold_into_one_listing():
    li = mod.build_listing([MINIMUM_HOUSING_OPEN, JUNK_VEHICLES_OPEN_SAME_PARCEL])
    assert li is not None
    ce = li.raw["code_enforcement"]
    assert ce["open_violations"] == 2
    assert ce["total_violations"] == 2
    assert ce["repeat_offender"] is True
    assert ce["violation_types"] == ["CE Junk Vehicles", "CE Minimum Housing Code"]
    # Newest open case (Junk Vehicles, 07-15) drives the headline case number.
    assert li.case_number == "CE-2026-00500"
    assert ce["opened"] == "2026-07-15"


def test_closed_case_is_dropped_and_does_not_count_as_open():
    li = mod.build_listing([MINIMUM_HOUSING_OPEN, CLOSED_CASE])
    ce = li.raw["code_enforcement"]
    assert ce["open_violations"] == 1
    assert ce["total_violations"] == 2
    assert ce["prior_cases"] == 1


def test_property_with_only_closed_cases_produces_no_listing():
    assert mod.build_listing([CLOSED_CASE]) is None


def test_government_owner_case_dropped():
    assert mod.build_listing([GOV_OWNER_CASE]) is None


def test_case_with_no_address_or_parcel_is_dropped():
    assert mod.build_listing([NO_KEY_CASE]) is None


def test_build_listing_with_no_rows_returns_none():
    assert mod.build_listing([]) is None


# ---------------------------------------------------------------------------
# vacancy_adjacent gating -- restricted to the categories tonight's real
# browser verification actually confirmed in live Greenville results (see
# module docstring): Minimum Housing, Public Nuisance, Junk Vehicles.
# ---------------------------------------------------------------------------
def test_zoning_only_case_is_open_but_not_vacancy_adjacent():
    from foreclosure_scraper.distress_score import _signals_for
    from foreclosure_scraper.signal_freshness import code_enforcement_open

    li = mod.build_listing([ZONING_ONLY_OPEN])
    ce = li.raw["code_enforcement"]
    assert ce["severe"] is False
    assert ce["vacancy_adjacent"] is False
    assert ce["has_open"] is True                 # still a real, visible open case
    assert "distressed" not in li.raw
    assert code_enforcement_open(ce) is False
    names = [n for n, _b, _w in _signals_for(li)]
    assert "code_enforcement" not in names         # no PROPERTY credit from this alone


def test_public_nuisance_case_is_vacancy_adjacent():
    row = dict(MINIMUM_HOUSING_OPEN, CaseTypeName="CE Public Nuisance Violations")
    li = mod.build_listing([row])
    ce = li.raw["code_enforcement"]
    assert ce["severe"] is True
    assert ce["vacancy_adjacent"] is True


def test_junk_vehicles_case_is_vacancy_adjacent():
    row = dict(MINIMUM_HOUSING_OPEN, CaseTypeName="CE Junk Vehicles")
    li = mod.build_listing([row])
    ce = li.raw["code_enforcement"]
    assert ce["severe"] is True
    assert ce["vacancy_adjacent"] is True


def test_code_enforcement_signal_is_scored_when_vacancy_adjacent():
    from foreclosure_scraper.distress_score import _signals_for

    li = mod.build_listing([MINIMUM_HOUSING_OPEN])
    names = [n for n, _b, _w in _signals_for(li)]
    assert "code_enforcement" in names


# ---------------------------------------------------------------------------
# _group_key / helpers
# ---------------------------------------------------------------------------
def test_group_key_prefers_parcel_over_address():
    assert mod._group_key(MINIMUM_HOUSING_OPEN) == ("parcel", "12345-6789")


def test_group_key_falls_back_to_address_without_a_parcel():
    row = dict(MINIMUM_HOUSING_OPEN)
    row.pop("ParcelNumber")
    assert mod._group_key(row) == ("addr", "411 EVANS ST")


def test_parse_date_handles_iso_and_dotnet_json_date():
    assert mod._parse_date("2026-06-01T00:00:00") == date(2026, 6, 1)
    assert mod._parse_date("2026-06-01") == date(2026, 6, 1)
    assert mod._parse_date("/Date(1748736000000)/") == date(2025, 6, 1)
    assert mod._parse_date(None) is None
    assert mod._parse_date("") is None
    assert mod._parse_date("not a date") is None


# ---------------------------------------------------------------------------
# RAW_KEEP / registration
# ---------------------------------------------------------------------------
def test_code_enforcement_already_in_raw_keep_wildcard():
    from foreclosure_scraper.web_artifact import RAW_KEEP

    assert RAW_KEEP.get("code_enforcement") == "*"


def test_scraper_registered():
    from foreclosure_scraper.scrapers._registry import all_scrapers

    slugs = {s.slug for s in all_scrapers()}
    assert SLUG in slugs


def test_scraper_whitelisted_as_dateless():
    from foreclosure_scraper.main import DATELESS_OK_SOURCES

    assert SLUG in DATELESS_OK_SOURCES


# ---------------------------------------------------------------------------
# Live smoke (network-gated). Written to pass in EITHER the current confirmed-
# down state or a future healed state, so it does not need rewriting the moment
# this tenant's backend recovers -- it only asserts "never a silent/misleading
# zero" (same convention as the Spartanburg EnerGov sibling's own live test).
# ---------------------------------------------------------------------------
@pytest.mark.skipif(
    os.environ.get("RUN_NETWORK_TESTS") != "1",
    reason="hits live cityofgreenvillenc-energovweb.tylerhost.net — set RUN_NETWORK_TESTS=1",
)
def test_live_reports_blocked_not_a_silent_zero_while_backend_is_down():
    s = _s()
    rows = asyncio.run(s.safe_run())
    if s.last_outcome == "OK":
        # Backend has healed since this was written -- real rows should exist.
        assert rows, "backend reports OK but returned no rows"
        for li in rows:
            assert li.state == "NC" and li.county == "Pitt"
            assert li.parcel_id or li.street_address
    else:
        # Still down: must be reported as BLOCKED (base_scraper.py's own 5xx
        # classification), never as a clean OUTCOME_ZERO -- that would silently
        # look like "Greenville genuinely has no code cases", which is false
        # (tonight's own browser verification saw 95 real results) and exactly
        # the failure mode this module exists to avoid.
        assert rows == []
        assert s.last_outcome == "BLOCKED", (
            f"expected BLOCKED while backend is down, got {s.last_outcome!r} "
            f"({s.last_reason!r})")
