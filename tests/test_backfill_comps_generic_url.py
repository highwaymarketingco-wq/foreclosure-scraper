"""scripts/backfill_comps.py's _is_structurally_generic_url() (2026-12-17).

Added after analyzing a full night's worth of patch_existing_rows()'s own
unsafe_identity_skipped output from VM1's comps sweep (logs/comps_sweep_20261206.log):
836 total catches collapsing to just 13 distinct url: keys, each one a candidate row with
no parcel_id/street_address/case_number whose live HomeHarvest fetch was always going to be
wasted, since patch_existing_rows()'s own board-wide collision check was always going to
throw the resulting patch away. _is_structurally_generic_url() lets backfill_comps.py's
candidate collection recognize the confirmed patterns up front and skip the live fetch,
without touching patch_existing_rows()'s own correctness-critical collision check at all.

Covers:
  1. Every one of the 13 real catches from the log is classified correctly: the 10 that
     match a known generic pattern (fema.gov/disaster, terryhowe.com/auctions, the enotice
     search endpoint, the arcgis FeatureServer root) -> True; the 3 landandfarm.com per-listing
     URLs, deliberately left off the pattern list -> False.
  2. A genuinely unique per-record URL (a jail roster's own docket detail page, the exact
     shape backfill_jail_rosters.py's own "blanket url: refusal destroyed real work" incident
     was about) is never flagged, including on the SAME host as a listed rule when the path
     doesn't match that rule's prefix.
  3. www scheme/host normalization: http vs https and a leading "www." don't change the
     verdict.
  4. A malformed/non-URL string (not a real url:-branch value) returns False rather than
     raising.
  5. The candidate-collection loop in main() actually skips a structurally-generic url:-keyed
     row before it reaches `candidates` (never built into a Listing passed to the live
     enrich_with_comps() phase), while an ordinary url:-keyed row with no match passes
     through unaffected.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pytest  # noqa: E402

import backfill_comps as B  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

# The 13 real catches, verbatim from logs/comps_sweep_20261206.log's own
# unsafe_identity_skipped output (url: prefix stripped -- that's a dedupe_key() framing
# concern, not this function's own input shape).
REAL_GENERIC_CATCHES = [
    "https://www.fema.gov/disaster/3637",
    "https://www.fema.gov/disaster/3632",
    "https://us-central1-enotice-production.cloudfunctions.net/api/search/public-notices"
    "#CQQle3Xg8Sh1mg9ylKeI-3",
    "https://terryhowe.com/auctions/homes-commercial-building-lots-in-south-carolina/",
    "https://terryhowe.com/auctions/homes-lots-vehicles-in-sc/",
    "https://terryhowe.com/auctions/homes-acreage-lots-in-south-carolina/",
    "https://terryhowe.com/auctions/homes-lots-land-and-commercial-in-south-carolina-and-"
    "north-carolina/",
    "https://terryhowe.com/auctions/restaurant-homes-acreage-lots-in-south-carolina/",
    "https://services9.arcgis.com/HoRra3ATPLGmyjn6/arcgis/rest/services/"
    "City_Owned_and_Vacant_Properties/FeatureServer/0",
]

# www.burkenc.org/ (Burke County NC's bare homepage root) was the 11th real catch in the
# same log analysis, but is deliberately NOT one of this function's named rules: see
# test_bare_root_url_on_an_unlisted_host_is_not_flagged_by_this_function for why (every row
# sharing that exact literal string is guaranteed to collide board-wide, so
# patch_existing_rows()'s own existing check always catches it without needing a dedicated
# rule here).
REAL_LANDANDFARM_NOT_GENERIC = [
    "https://www.landandfarm.com/property/10-100-acres-overlooking-downtown-asheville-"
    "hsid0108-39220944/",
    "https://www.landandfarm.com/property/62-acres-in-barnardsville-nc-from-pond-to-peak-"
    "37495673/",
    "https://www.landandfarm.com/property/beautiful-10-acre-tract-in-barnardsville-"
    "41846084/",
]


@pytest.mark.parametrize("url", REAL_GENERIC_CATCHES)
def test_real_named_pattern_catches_classified_generic(url):
    assert B._is_structurally_generic_url(url) is True


@pytest.mark.parametrize("url", REAL_LANDANDFARM_NOT_GENERIC)
def test_landandfarm_per_listing_urls_not_classified_generic(url):
    """Deliberately off the pattern list -- looks exactly like a genuine per-property
    permalink, unlike every pattern this function does recognize. See the module comment
    for why folding it in would repeat patch_existing_rows()'s own documented over-broad-url:
    -refusal regression."""
    assert B._is_structurally_generic_url(url) is False


def test_unique_per_booking_docket_url_not_flagged():
    """The exact shape backfill_jail_rosters.py's own incident comment describes as a
    genuinely-unique per-record identity -- a specific detail page, not a domain root or a
    known catalog/search/service-root path."""
    assert B._is_structurally_generic_url(
        "https://jailtracker.example.gov/omsweb/detail/12345678") is False


def test_same_host_different_path_not_flagged():
    """fema.gov's OWN newsroom article path is a real, specific page -- only /disaster/<n>
    is the always-many-properties shape."""
    assert B._is_structurally_generic_url("https://www.fema.gov/press-release/20261201/real-"
                                           "article-slug") is False


def test_arcgis_featureserver_with_query_string_still_flagged():
    assert B._is_structurally_generic_url(
        "https://services1.arcgis.com/abc123/arcgis/rest/services/Parcels/FeatureServer/3"
        "?f=json") is True


def test_arcgis_feature_query_is_not_a_layer_root():
    """A real single-feature query (an objectid filter) is NOT the layer root -- this
    function only recognizes the bare layer endpoint, the shape that is always every
    feature in the layer, never one."""
    assert B._is_structurally_generic_url(
        "https://services1.arcgis.com/abc123/arcgis/rest/services/Parcels/FeatureServer/3/"
        "query?objectid=4821") is False


def test_scheme_and_www_do_not_change_the_verdict():
    assert B._is_structurally_generic_url("http://fema.gov/disaster/9999") is True
    assert B._is_structurally_generic_url("https://www.terryhowe.com/auctions/x/") is True


def test_deq_nc_underground_storage_tanks_page_flagged_generic():
    """deq.nc.gov/.../underground-storage-tanks -- found live 2026-12-19, Cumberland NC:
    a bulk import's fallback source_url for the whole UST registry, recurring across
    multiple counties tonight (Guilford, Forsyth) before dominating 1,081 of 1,500
    candidates (82%) in one Cumberland batch."""
    assert B._is_structurally_generic_url(
        "https://www.deq.nc.gov/about/divisions/waste-management/"
        "underground-storage-tanks") is True


def test_deq_nc_other_division_pages_not_flagged():
    """Only the underground-storage-tanks sub-path is generic -- a different DEQ division
    page is a real, specific page."""
    assert B._is_structurally_generic_url(
        "https://www.deq.nc.gov/about/divisions/air-quality") is False


def test_catawba_delinquent_advertisement_list_flagged_generic():
    """catawbacountync.gov's delinquent-tax advertisement-list PDF -- found live 2026-12-19:
    one bulk document naming every delinquent parcel for a given year, used as the fallback
    source_url for the whole list. Dominated 4,579 of 7,587 still-missing Catawba rows
    (60%). The prefix stops short of the year suffix so every edition is caught."""
    assert B._is_structurally_generic_url(
        "https://www.catawbacountync.gov/site/assets/files/11653/"
        "delinquent_advertisement_list-hdr_2026.pdf") is True
    assert B._is_structurally_generic_url(
        "https://www.catawbacountync.gov/site/assets/files/11653/"
        "delinquent_advertisement_list-hdr_2025.pdf") is True


def test_catawba_other_assets_not_flagged():
    """A different document under the same county site is a real, specific reference --
    only the delinquent-advertisement-list family is generic."""
    assert B._is_structurally_generic_url(
        "https://www.catawbacountync.gov/site/assets/files/11653/budget_report.pdf") is False


def test_malformed_url_returns_false_not_raise():
    assert B._is_structurally_generic_url("not a url at all :::") is False
    assert B._is_structurally_generic_url("") is False


def test_bare_root_url_on_an_unlisted_host_is_not_flagged_by_this_function():
    """_is_structurally_generic_url() only recognizes the named domain+path rules, the GIS
    service-root shape, and the explicit _BARE_ROOT_GENERIC_HOSTS list -- an UNLISTED host's
    bare-root source_url is instead guaranteed to be caught by patch_existing_rows()'s own
    existing board-wide collision check, since by construction every row sharing that exact
    bare-root string collides; see the module comment. (That correctness backstop is NOT a
    throughput guarantee -- see test_known_bare_root_host_is_flagged_generic for the real
    incident that forced a narrow, named exception to this default.)"""
    assert B._is_structurally_generic_url("https://www.somecountygov.example/") is False


def test_known_bare_root_host_is_flagged_generic():
    """bcpwa.ncptscloud.com/ -- found live 2026-12-18, Guilford NC: the fallback url: identity
    for 3,383 rows, dense enough in board order to fill --max-rows on four consecutive
    invocations with zero progress each time (every candidate stripped by patch_existing_
    rows()'s board-wide unsafe-identity guard, so none ever exits the candidate pool -- a real
    stuck loop, not just wasted work). Narrowly listed, not a blanket bare-root rule."""
    assert B._is_structurally_generic_url("https://bcpwa.ncptscloud.com/") is True
    assert B._is_structurally_generic_url("https://bcpwa.ncptscloud.com") is True


def test_bare_root_rule_does_not_match_a_real_path_on_the_same_host():
    """The bare-root rule is scoped to the root path only -- a real per-record path on the
    SAME host (hypothetically) must not be swept in by it."""
    assert B._is_structurally_generic_url(
        "https://bcpwa.ncptscloud.com/parcel/12345") is False


def _comps_row(i, source_url, parcel_id=None, state="NC", county="Buncombe", street_address=None):
    return {
        "state": state, "county": county, "parcel_id": parcel_id,
        "street_address": street_address,
        "zip_code": None, "case_number": None, "source_url": source_url,
        "listing_type": "foreclosure", "city": None, "latitude": None, "longitude": None,
        "property_kind": None, "living_sqft": None, "bedrooms": None, "bathrooms": None,
        "year_built": None, "lot_size_sqft": None, "acreage": None, "market_value": None,
        "tax_value": None, "land_use": None, "description": None,
        "source": "national.fema_disaster_bulk", "raw": {},
    }


def test_candidate_collection_skips_generic_url_rows_before_the_live_fetch(tmp_path, monkeypatch):
    rows = [
        _comps_row(1, "https://www.fema.gov/disaster/3637"),
        _comps_row(2, "https://www.fema.gov/disaster/3637"),
        _comps_row(3, "https://terryhowe.com/auctions/some-auction/"),
        _comps_row(4, "https://www.landandfarm.com/property/real-looking-listing-12345/",
                   street_address="4 MAIN ST"),
        {**_comps_row(5, "https://jailtracker.example.gov/omsweb/detail/999",
                      street_address="5 MAIN ST"),
         "parcel_id": "1234567890"},
    ]
    monkeypatch.setattr(B, "iter_board_rows_with_detail", lambda path, keys: iter(rows))

    captured = {}

    async def fake_enrich(candidates):
        captured["candidates"] = list(candidates)
        return {"backfilled": 0}

    monkeypatch.setattr(B, "enrich_with_comps", fake_enrich)
    monkeypatch.setattr(sys, "argv", ["backfill_comps.py", "--dry-run", "--max-rows", "10"])
    B.main()

    kept_sources = {li.source_url for li in captured["candidates"]}
    assert kept_sources == {
        "https://www.landandfarm.com/property/real-looking-listing-12345/",
        "https://jailtracker.example.gov/omsweb/detail/999",
    }
    assert len(captured["candidates"]) == 2
