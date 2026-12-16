"""Phase 3 of the 2026-12-16 merge_prior_board streaming fix: the hoisted
batch-lookup builders in chunked_enrichment.py must produce results
identical to calling link_validator.validate() / enrichment_courts.
enrich_with_court_records() on the whole board at once, while building
their underlying network batch (the url->verdict map; the NC case index;
the SC per-county case map) only ONCE regardless of how many chunks the
listings end up split across -- that's the whole point of hoisting them.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from foreclosure_scraper.chunked_enrichment import (
    apply_court_lookups,
    apply_url_verdicts,
    build_nc_case_index,
    build_sc_case_map,
    build_url_verdicts,
    chunk_listings,
    run_chunked_sequential_chain,
)
from foreclosure_scraper.enrichment_courts import enrich_with_court_records
from foreclosure_scraper.link_validator import validate
from foreclosure_scraper.models import Listing, ListingType, PropertyKind


def _li(url="http://example.com/x", **kw) -> Listing:
    base = dict(
        source="x", source_url=url,
        listing_type=ListingType.LIS_PENDENS, property_kind=PropertyKind.UNKNOWN,
        first_seen=datetime.utcnow(), last_seen=datetime.utcnow(), raw={},
    )
    base.update(kw)
    return Listing(**base)


def _resp(status_code: int):
    r = MagicMock(spec=httpx.Response)
    r.status_code = status_code
    return r


def _mock_client(head_status=200):
    c = AsyncMock()
    c.head = AsyncMock(return_value=_resp(head_status))
    return c


def _patched_client(c):
    """Context-manager patch matching chunked_enrichment.py's own `client` import."""
    cm = MagicMock()
    cm.return_value.__aenter__ = AsyncMock(return_value=c)
    cm.return_value.__aexit__ = AsyncMock(return_value=None)
    return patch("foreclosure_scraper.chunked_enrichment.client", cm)


# ---------------------------------------------------------------------------
# Link validation
# ---------------------------------------------------------------------------

def test_build_and_apply_url_verdicts_matches_plain_validate():
    """Same listings, same mocked network: the hoisted build+apply path must
    tag identically to calling validate() on the whole list at once."""
    listings_a = [_li(url="https://example.com/case/1"),
                  _li(url="https://example.com/case/2")]
    listings_b = [_li(url="https://example.com/case/1"),
                  _li(url="https://example.com/case/2")]

    c = _mock_client(head_status=200)
    with patch("foreclosure_scraper.link_validator.client") as mock_client:
        mock_client.return_value.__aenter__ = AsyncMock(return_value=c)
        mock_client.return_value.__aexit__ = AsyncMock(return_value=None)
        expected = asyncio.run(validate(listings_a))

    c2 = _mock_client(head_status=200)
    with _patched_client(c2):
        raw_rows = [{"source_url": li.source_url, "raw": li.raw} for li in listings_b]
        verdicts = asyncio.run(build_url_verdicts(raw_rows))
    apply_url_verdicts(listings_b, verdicts)

    for a, b in zip(expected, listings_b):
        assert a.raw["link_check"]["status"] == b.raw["link_check"]["status"]
        assert a.raw["link_check"]["http"] == b.raw["link_check"]["http"]


def test_build_url_verdicts_dedupes_shared_urls_to_one_check():
    """2026 Asheville-style fact pattern: many rows share one URL. The whole
    reason to hoist this is so that still costs ONE HTTP check, not one per
    row and not one per chunk."""
    shared = "https://example.com/shared-tax-sale-pdf"
    raw_rows = [{"source_url": shared, "raw": {}} for _ in range(50)]
    c = _mock_client(head_status=200)
    with _patched_client(c):
        verdicts = asyncio.run(build_url_verdicts(raw_rows))
    assert c.head.call_count == 1, "shared url checked more than once"
    assert verdicts[shared]["status"] == "ok"


def test_apply_url_verdicts_never_drops_a_listing_with_no_entry():
    li = _li(url="https://example.com/not-in-the-map")
    out = apply_url_verdicts([li], {})
    assert len(out) == 1
    assert "link_check" not in (out[0].raw or {})


def test_url_verdicts_split_across_two_chunks_matches_one_chunk():
    """The actual chunking scenario: build once from the full set, then apply
    to two separate chunks -- results must match applying to one chunk of
    everything."""
    rows = [_li(url=f"https://example.com/case/{i}") for i in range(6)]
    raw_rows = [{"source_url": li.source_url, "raw": li.raw} for li in rows]

    c = _mock_client(head_status=200)
    with _patched_client(c):
        verdicts = asyncio.run(build_url_verdicts(raw_rows))

    one_chunk = [_li(url=f"https://example.com/case/{i}") for i in range(6)]
    apply_url_verdicts(one_chunk, verdicts)

    two_chunks_a = [_li(url=f"https://example.com/case/{i}") for i in range(3)]
    two_chunks_b = [_li(url=f"https://example.com/case/{i}") for i in range(3, 6)]
    apply_url_verdicts(two_chunks_a, verdicts)
    apply_url_verdicts(two_chunks_b, verdicts)
    combined = two_chunks_a + two_chunks_b

    for a, b in zip(one_chunk, combined):
        assert a.raw["link_check"] == b.raw["link_check"]


# ---------------------------------------------------------------------------
# Court records: NC
# ---------------------------------------------------------------------------

def test_build_nc_case_index_is_a_thin_passthrough():
    fake_index = {"26CV001234": {"debtors": [{"name": "Jane Doe"}]}}
    with patch("foreclosure_scraper.enrichment_courts._build_nc_case_index",
               new=AsyncMock(return_value=fake_index)):
        out = asyncio.run(build_nc_case_index())
    assert out is fake_index


def test_nc_lookups_match_plain_enrich_with_court_records():
    hit = {"debtors": [{"name": "Jane Doe"}], "creditors": [{"name": "Acme Bank"}],
           "causeOfActionDesc": "FC", "location": "Wake", "orderedDate": "2026-01-01"}
    nc_index = {"26CV001234": hit}

    li_a = _li(state="NC", case_number="26 CV 001234")
    li_b = _li(state="NC", case_number="26 CV 001234")

    with patch("foreclosure_scraper.enrichment_courts._build_nc_case_index",
               new=AsyncMock(return_value=nc_index)):
        asyncio.run(enrich_with_court_records([li_a]))

    apply_court_lookups([li_b], nc_index, {})

    assert li_a.defendant == li_b.defendant == "Jane Doe"
    assert li_a.plaintiff == li_b.plaintiff == "Acme Bank"


# ---------------------------------------------------------------------------
# Court records: SC
# ---------------------------------------------------------------------------

def test_build_sc_case_map_scrapes_each_needed_county_once():
    """The serious finding from Phase 2: SC Public Index is legally
    access-gated and breaker-protected. Many rows in the same county must
    still mean ONE scrape of that county, not one per row."""
    rows = [{"state": "SC", "county": "Spartanburg", "case_number": f"2026CP4200{i}"}
            for i in range(10)]
    rows.append({"state": "SC", "county": "Anderson", "case_number": "2026CP0100001"})
    rows.append({"state": "SC", "county": "NotARealCounty", "case_number": "2026CP9999999"})
    rows.append({"state": "NC", "county": "Spartanburg", "case_number": "should-be-ignored"})
    rows.append({"state": "SC", "county": "Spartanburg", "case_number": None})

    scrape_calls = []

    async def fake_scrape(county, sink=None):
        scrape_calls.append(county)
        return [_li(case_number="2026CP420001", plaintiff="Plaintiff X", defendant="Defendant Y")]

    with patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=fake_scrape):
        sc_map = asyncio.run(build_sc_case_map(rows))

    assert sorted(scrape_calls) == ["Anderson", "Spartanburg"], \
        "scraped a county more than once, or scraped an unneeded/invalid one"
    assert sc_map["2026CP420001"]["plaintiff"] == "Plaintiff X"


def test_sc_lookups_match_plain_enrich_with_court_records():
    async def fake_scrape(county, sink=None):
        return [_li(case_number="2026CP4200042", plaintiff="Plaintiff X", defendant="Defendant Y")]

    li_a = _li(state="SC", county="Spartanburg", case_number="2026CP4200042")
    li_b = _li(state="SC", county="Spartanburg", case_number="2026CP4200042")

    with patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=fake_scrape):
        asyncio.run(enrich_with_court_records([li_a]))
        sc_map = asyncio.run(build_sc_case_map(
            [{"state": "SC", "county": "Spartanburg", "case_number": "2026CP4200042"}]))

    apply_court_lookups([li_b], {}, sc_map)

    assert li_a.plaintiff == li_b.plaintiff == "Plaintiff X"
    assert li_a.defendant == li_b.defendant == "Defendant Y"


def test_sc_case_map_empty_when_nothing_needed():
    """No SC+case_number rows at all -- must not scrape anything."""
    with patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=AsyncMock(side_effect=AssertionError("must not scrape"))):
        sc_map = asyncio.run(build_sc_case_map([{"state": "NC", "county": "Wake"}]))
    assert sc_map == {}


def test_apply_court_lookups_counts_match_combined_across_two_chunks():
    """Splitting into chunks must not change the total counted -- same
    invariant main.py will rely on when summing counts across chunks."""
    nc_index = {"26CV000001": {"debtors": [{"name": "D1"}]},
                "26CV000002": {"debtors": [{"name": "D2"}]}}

    def _rows():
        return [_li(state="NC", case_number="26CV000001"),
                _li(state="NC", case_number="26CV000002"),
                _li(state="NC", case_number="26CV999999")]  # no match

    one_counts: dict = {}
    apply_court_lookups(_rows(), nc_index, {}, one_counts)

    chunk_counts: dict = {}
    fresh = _rows()
    apply_court_lookups([fresh[0]], nc_index, {}, chunk_counts)
    apply_court_lookups([fresh[1], fresh[2]], nc_index, {}, chunk_counts)

    assert one_counts == chunk_counts


# ---------------------------------------------------------------------------
# run_chunked_sequential_chain: the full orchestration, chunked.
# ---------------------------------------------------------------------------

def test_chunked_chain_matches_running_the_four_functions_directly():
    """The core equivalence proof: chunk_size smaller than the list, vs.
    calling validate()/enrich_with_court_records() on the whole list at
    once -- same link tags, same field fills, either way. No street_address
    on any row, so the real enrich_gis is a genuine no-op network-wise on
    both sides (its own row-independence is already Phase 2's finding, not
    what this test is proving)."""
    nc_index = {"26CV000001": {"debtors": [{"name": "Jane Doe"}],
                                "creditors": [{"name": "Acme Bank"}]}}

    async def fake_sc_scrape(county, sink=None):
        return [_li(case_number="2026CP4200099", plaintiff="SC Plaintiff", defendant="SC Defendant")]

    def _rows():
        return [
            _li(url="https://example.com/case/0", state="NC", case_number="26CV000001"),
            _li(url="https://example.com/case/1", state="SC", county="Spartanburg",
                case_number="2026CP4200099"),
            _li(url="https://example.com/case/2", state="NC", case_number="26CV999999"),
            _li(url="https://example.com/case/3"),
            _li(url="https://example.com/case/0"),  # shares row 0's url
        ]

    c1 = _mock_client(head_status=200)
    with patch("foreclosure_scraper.link_validator.client") as mock_client, \
         patch("foreclosure_scraper.enrichment_courts._build_nc_case_index",
               new=AsyncMock(return_value=nc_index)), \
         patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=fake_sc_scrape):
        mock_client.return_value.__aenter__ = AsyncMock(return_value=c1)
        mock_client.return_value.__aexit__ = AsyncMock(return_value=None)
        expected = _rows()
        expected = asyncio.run(validate(expected, workers=4))
        asyncio.run(enrich_with_court_records(expected))

    c2 = _mock_client(head_status=200)
    with patch("foreclosure_scraper.chunked_enrichment.client") as mock_client2, \
         patch("foreclosure_scraper.enrichment_courts._build_nc_case_index",
               new=AsyncMock(return_value=nc_index)), \
         patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=fake_sc_scrape):
        mock_client2.return_value.__aenter__ = AsyncMock(return_value=c2)
        mock_client2.return_value.__aexit__ = AsyncMock(return_value=None)
        actual = _rows()
        asyncio.run(run_chunked_sequential_chain(
            actual, chunk_size=2, link_budget_s=30, gis_budget_s=30,
            court_budget_s=30, court_off=False, link_check_workers=4))

    for e, a in zip(expected, actual):
        assert e.raw.get("link_check", {}).get("status") == a.raw.get("link_check", {}).get("status")
        assert e.defendant == a.defendant
        assert e.plaintiff == a.plaintiff


def test_chunked_chain_court_off_scrapes_nothing():
    rows = [_li(state="SC", county="Spartanburg", case_number="2026CP4200099")]
    with patch("foreclosure_scraper.scrapers.counties_sc.sc_public_index._scrape_county",
               new=AsyncMock(side_effect=AssertionError("must not scrape when court_off"))), \
         patch("foreclosure_scraper.chunked_enrichment.client") as mock_client:
        c = _mock_client(head_status=200)
        mock_client.return_value.__aenter__ = AsyncMock(return_value=c)
        mock_client.return_value.__aexit__ = AsyncMock(return_value=None)
        stats = asyncio.run(run_chunked_sequential_chain(
            rows, chunk_size=10, link_budget_s=30, gis_budget_s=30,
            court_budget_s=30, court_off=True))
    assert stats["court_off"] is True
    assert rows[0].plaintiff is None and rows[0].defendant is None


def test_chunked_chain_gis_failure_sticks_for_later_chunks():
    """Mirrors enrich_gis()'s un-chunked failure mode: today, one uncaught
    exception aborts GIS for the rest of the run. Chunked, the first
    chunk's failure must stop later chunks from even trying -- not retry
    per chunk as if each were independent."""
    rows = [_li(url=f"https://example.com/case/{i}") for i in range(4)]
    gis_mock = AsyncMock(side_effect=RuntimeError("boom"))
    with patch("foreclosure_scraper.chunked_enrichment.client") as mock_client, \
         patch("foreclosure_scraper.enrichment_arcgis.enrich", new=gis_mock):
        c = _mock_client(head_status=200)
        mock_client.return_value.__aenter__ = AsyncMock(return_value=c)
        mock_client.return_value.__aexit__ = AsyncMock(return_value=None)
        stats = asyncio.run(run_chunked_sequential_chain(
            rows, chunk_size=1, link_budget_s=30, gis_budget_s=30,
            court_budget_s=30, court_off=True))
    assert stats["gis_failed"] is True
    assert gis_mock.call_count == 1, "gis retried after its first failure instead of sticking"


def test_chunked_chain_gis_budget_is_cumulative_not_per_chunk():
    """The behavior change flagged and approved before building this: once
    the cumulative gis budget is exhausted, later chunks must skip gis
    entirely rather than each getting a fresh budget."""
    rows = [_li(url=f"https://example.com/case/{i}") for i in range(3)]
    gis_mock = AsyncMock(return_value=None)
    # 6 time.monotonic() calls per chunk (link t0/elapsed, gis t0/elapsed,
    # court t0/elapsed), 3 chunks = 18 values. Only the gis pair (3rd/4th
    # per chunk) is engineered to matter: chunk 1 "costs" 50s (0->50,
    # cumulative 50 < budget 100, gis ran); chunk 2 "costs" 110s more
    # (50->160, cumulative 160 > 100 once updated, but the ran ALREADY
    # happened this iteration since the check used the pre-chunk value 50);
    # chunk 3's check then sees cumulative 160 >= 100 and must skip gis.
    times = [
        0, 0,      0, 50,     50, 50,    # chunk 1: link, gis(0->50), court
        50, 50,    50, 160,   160, 160,  # chunk 2: link, gis(50->160), court
        160, 160,  160, 160,  160, 160,  # chunk 3: link, gis skipped, court
    ]
    with patch("foreclosure_scraper.chunked_enrichment.client") as mock_client, \
         patch("foreclosure_scraper.enrichment_arcgis.enrich", new=gis_mock), \
         patch("foreclosure_scraper.chunked_enrichment._clock", side_effect=times):
        c = _mock_client(head_status=200)
        mock_client.return_value.__aenter__ = AsyncMock(return_value=c)
        mock_client.return_value.__aexit__ = AsyncMock(return_value=None)
        asyncio.run(run_chunked_sequential_chain(
            rows, chunk_size=1, link_budget_s=0, gis_budget_s=100,
            court_budget_s=0, court_off=True))
    assert gis_mock.call_count == 2, "gis budget was not tracked cumulatively across chunks"
