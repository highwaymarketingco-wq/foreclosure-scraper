"""enrich_deed_chain should also read raw.county_deed_ref and raw.rod_chain -- both already
fetched by other enrichers but, until 2026-12-10, never consumed here (found via the
low-yield-families Workflow investigation of gap_matrix's deed_chain family).
Every parcel, owner and address here is made up."""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper.enrichment_deed_chain import enrich_deed_chain
from foreclosure_scraper.enrichment_geocode import COUNTY_SEAT_CENTROIDS
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

NOW = datetime(2026, 12, 10)
LAT, LNG = next(iter(COUNTY_SEAT_CENTROIDS.values()))


def _li(parcel=None, street=None, raw=None, lat=LAT, lng=LNG):
    return Listing(source="s", source_url="https://x.invalid/1", listing_type=ListingType.TAX_LIEN,
                   property_kind=PropertyKind.UNKNOWN, state="NC", county="Sample",
                   parcel_id=parcel, street_address=street, owner_name="ALPHA ANN",
                   latitude=lat, longitude=lng, first_seen=NOW, last_seen=NOW, raw=raw or {})


def test_county_deed_ref_contributes_a_record_on_a_real_parcel():
    li = _li(parcel="1357-24-6801", street="11 Test Rd", lat=35.111, lng=-81.222,
              raw={"county_deed_ref": {"source": "nc_onemap", "parno": "1357246801",
                                        "book": "6508", "page": "1824", "date": "2025-07-16"}})
    enrich_deed_chain([li])
    chain = li.raw["deed_chain"]["transfers"]
    assert chain[0]["book"] == "6508"
    assert chain[0]["page"] == "1824"
    assert chain[0]["date"] == "2025-07-16"
    assert chain[0]["source"] == "county_deed_ref"


def test_county_deed_ref_is_withheld_at_a_fallback_point():
    li = _li(raw={"county_deed_ref": {"source": "nc_onemap", "parno": "x",
                                       "book": "6508", "page": "1824", "date": "2025-07-16"}})
    enrich_deed_chain([li])
    assert "deed_chain" not in li.raw


def test_county_deed_ref_with_no_book_is_not_a_junk_record():
    li = _li(parcel="1357-24-6801", street="11 Test Rd", lat=35.111, lng=-81.222,
              raw={"county_deed_ref": {"source": "nc_onemap", "parno": "1357246801",
                                        "book": None, "page": None, "date": None}})
    enrich_deed_chain([li])
    assert "deed_chain" not in li.raw


def test_rod_chain_last_deed_and_prior_instruments_both_contribute():
    # binding=book_page: a confirmed chain, so this source's own mechanics (both entries land
    # in the chain) are being tested here, not the binding gate itself (see the _unbound test
    # below for that).
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "ok", "reason": None,
        "binding": {"status": "book_page"},
        "last_deed": {"recorded": "2026-03-02", "book": "156-M", "page": "867",
                       "type": "DEED", "grantors": ["BETA BUILDERS LLC"],
                       "grantees": ["ALPHA ANN"]},
        "prior_instruments": [{"recorded": "2024-01-05", "book": "144-V", "page": "752",
                                "type": "DEED", "grantors": ["GAMMA CORP"],
                                "grantees": ["BETA BUILDERS LLC"]}],
    }})
    enrich_deed_chain([li])
    chain = li.raw["deed_chain"]["transfers"]
    assert len(chain) == 2
    assert {r["source"] for r in chain} == {"rod_chain"}
    newest = chain[0]
    assert newest["date"] == "2026-03-02"
    assert newest["grantor"] == "BETA BUILDERS LLC"
    assert newest["grantee"] == "ALPHA ANN"
    assert newest["grantors"] == ["BETA BUILDERS LLC"]


def test_rod_chain_multiple_grantors_are_joined_for_the_singular_field():
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "ok", "reason": None,
        "binding": {"status": "sale_date"},
        "last_deed": {"recorded": "2024-04-03", "book": "145-X", "page": "894",
                       "type": "DEED",
                       "grantors": ["WALKER DIANE L"],
                       "grantees": ["WALKER ALAN R", "WALKER ALAN RAY -AKA", "ALPHA ANN"]},
    }})
    enrich_deed_chain([li])
    chain = li.raw["deed_chain"]["transfers"]
    assert chain[0]["grantee"] == "WALKER ALAN R; WALKER ALAN RAY -AKA; ALPHA ANN"


def test_rod_chain_stays_at_a_fallback_point_like_rod_docs():
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "ok", "reason": None,
        "binding": {"status": "book_page"},
        "last_deed": {"recorded": "2026-03-02", "book": "156-M", "page": "867",
                       "type": "DEED", "grantors": ["BETA BUILDERS LLC"],
                       "grantees": ["ALPHA ANN"]},
    }})
    enrich_deed_chain([li])
    assert li.raw["deed_chain"]["summary"]["chain_length"] == 1


def test_rod_chain_not_ok_status_contributes_nothing():
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "not_found", "reason": "no match",
    }})
    enrich_deed_chain([li])
    assert "deed_chain" not in li.raw


def test_rod_chain_unbound_name_only_goes_to_candidates_not_the_chain():
    # Owner directive 2026-12-23, after the board-wide audit found 46.9% (186/397) of stored
    # name_only rod_chain matches were a different person's deed: an entry whose OWN binding
    # isn't book_page/sale_date must never reach the stored chain, bound or not.
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "ok", "reason": None,
        "binding": {"status": "name_only"},
        "last_deed": {"recorded": "2026-03-02", "book": "156-M", "page": "867",
                       "type": "DEED", "grantors": ["BETA BUILDERS LLC"],
                       "grantees": ["ALPHA ANN"]},
        "prior_instruments": [{"recorded": "2024-01-05", "book": "144-V", "page": "752",
                                "type": "DEED", "grantors": ["GAMMA CORP"],
                                "grantees": ["BETA BUILDERS LLC"]}],
    }})
    enrich_deed_chain([li])
    assert "deed_chain" not in li.raw
    candidates = li.raw["deed_chain_candidates"]
    assert len(candidates) == 2
    assert {c["source"] for c in candidates} == {"rod_chain"}


def test_rod_chain_with_no_binding_field_at_all_is_treated_as_unbound():
    # A rod_chain result from before enrichment_rod_chain.bind_chain() existed, or from any
    # caller that never set binding, has no basis to trust -- missing binding must fail closed
    # to candidates, the same as an explicit name_only/unbound/contradicted status.
    li = _li(raw={"rod_chain": {
        "state": "SC", "county": "Spartanburg", "platform": "sc_logan_lookup",
        "owner_searched": "ALPHA ANN", "status": "ok", "reason": None,
        "last_deed": {"recorded": "2026-03-02", "book": "156-M", "page": "867",
                       "type": "DEED", "grantors": ["BETA BUILDERS LLC"],
                       "grantees": ["ALPHA ANN"]},
    }})
    enrich_deed_chain([li])
    assert "deed_chain" not in li.raw
    assert len(li.raw["deed_chain_candidates"]) == 1
