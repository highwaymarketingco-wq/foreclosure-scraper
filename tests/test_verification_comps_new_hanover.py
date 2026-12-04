"""verifiers/comps_new_hanover.py: the board's sold comps against New Hanover County NC's own
MapServer/1 ("IASTAX") ArcGIS table -- an unregistered sibling of the dead layer MapServer/0
("Parcel_Polygon") enrichment_arcgis.py already registers (geometry + PID/PIN only, no
address/price/date field), never referenced elsewhere in this codebase. See the module
docstring for the full architecture rationale: this is the first comps verifier whose county has
NO single combined situs column.

Fixture tests/fixtures/verification/comps_new_hanover.json.gz: REAL responses captured live on
2026-12-04 (split situs + sale columns only, as the verifier requests them) for:
  - "238 N Crestwood Dr" (real match, board $522,500 vs county SALE_PRICE "522500", SALE_DATE
    "2026-12-01 00:00:00", a single PARID, same-day date gap).
  - "238 Old Crestwood Dr" (a constructed broad-fallback trigger: the board text's "Old"
    qualifier isn't in the county's real ADRSTR="CRESTWOOD" -- the primary query confirmed live
    to return zero rows, the broad query recovers the SAME real parcel as above).
  - "238 North Crestwood Dr" (a second, DIFFERENT broad-fallback trigger: the board text spells
    out the direction the county splits into its own ADRDIR column -- the primary query ("NORTH
    CRESTWOOD%") confirmed live to return zero rows too, the broad query recovers the SAME real
    parcel the same way).
  - "1903 Legare Ct" (a constructed-claim, real-parcels disambiguation case: TWO real PARIDs
    share ADRNO=1903/ADRSTR='LEGARE' -- R06007-004-003-033, SALE_DATE 2022-09-01, SALE_PRICE
    495000; and R06007-004-003-000, SALE_DATE 2005-06-02, SALE_PRICE 0 -- confirmed live).
  - "742 Imaginary Rd" (a constructed not-found address, confirmed live to return zero results
    on this layer, same naming convention as comps_rutherford.py's own not-found fixture).
No network.
"""
from __future__ import annotations

import asyncio
import copy
import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import enrichment_comps
from foreclosure_scraper import enrichment_gis_sale_crosscheck as xc
from foreclosure_scraper.verification import core
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import from_module
from foreclosure_scraper.verification.verifiers import comps_new_hanover as cn

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_new_hanover.json.gz")
    .read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 4)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cn.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp is tested against a `today` close to ITS OWN claimed sale -- same
#: discipline as every other comps verifier's own tests (the point of these tests is match/
#: not_found/disambiguation logic, not staleness itself). "crestwood"/"crestwood broad"/
#: "crestwood spelled out direction"/"imaginary not found" all claim a 2026 sale close enough to
#: the real TODAY that it barely matters; "legare disambiguation" claims a 2022 sale and needs
#: its own near-date so the freshness-window check doesn't mask the match-logic assertions.
_NEAR = {"crestwood": TODAY, "crestwood broad": TODAY, "crestwood spelled out direction": TODAY,
        "imaginary not found": TODAY, "legare disambiguation": date(2022, 9, 5)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cn)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cn.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cn.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cn.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cn.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cn._FIELDS.split(","))
    for personal in ("OWN1", "OWNER_NUM", "OWNER_STREET", "OWNER_CITY", "OWNER_STATE",
                     "OWNER_ZIP", "OWNER_ADDR1", "OWNER_ADDR2", "OWNER_ADDR3", "MAILING_ADDR"):
        assert personal not in cols
    # UNITNO/CITYNAME exist on the layer but are never requested either -- not personal, but
    # not used for matching or boundary (see module docstring).
    assert "UNITNO" not in cols and "CITYNAME" not in cols


def test_this_layer_is_not_the_one_enrichment_arcgis_registers():
    """The registered layer (MapServer/0, Parcel_Polygon) has no address/price/date field --
    this module deliberately uses a different sibling layer (MapServer/1, IASTAX) on the same
    service. Guard against someone "fixing" this back to the dead layer."""
    assert cn.LAYER.endswith("/MapServer/1")
    assert "/MapServer/0" not in cn.LAYER


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_new_hanover_rows_with_comps_only():
    r = _row("crestwood")
    assert cn.applies(r)
    assert cn.applies({**r, "county": "New Hanover County"})
    assert not cn.applies({**r, "county": "Pender"})
    assert not cn.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cn.applies(slim)
    assert not cn.applies({**r, "raw": {"comps": []}})
    assert not cn.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the multi-field WHERE clause itself (no network -- pure construction)
# ---------------------------------------------------------------------------

def test_street_where_is_an_integer_house_equality_and_a_street_like():
    parts = xc.parse_address("238 N Crestwood Dr")
    assert parts["house"] == "238" and parts["street"] == "CRESTWOOD"
    assert cn.street_where(parts) == "ADRNO=238 AND UPPER(ADRSTR) LIKE 'CRESTWOOD%'"
    # a single-word street: broad computes the identical string, same convention every
    # sibling's own street_where() already has for this case.
    assert cn.street_where(parts, broad=True) == cn.street_where(parts)


def test_street_where_never_constrains_on_adrsuf_or_adrdir():
    """The primary query is deliberately the MORE PERMISSIVE house+street-name-only form (see
    module docstring's THE WHERE CLAUSE ITSELF) -- ADRSUF/ADRDIR are read back from a matched
    row for bookkeeping, never part of the WHERE."""
    parts = xc.parse_address("238 N Crestwood Dr")
    where = cn.street_where(parts)
    assert "ADRSUF" not in where and "ADRDIR" not in where


def test_street_where_escapes_a_quote_in_the_street_name():
    parts = {"house": "12", "number_suffix": "", "direction": "", "street": "O'BRIEN",
             "street_type": "CT"}
    assert cn.street_where(parts) == "ADRNO=12 AND UPPER(ADRSTR) LIKE 'O''BRIEN%'"


def test_street_where_takes_the_longest_word_when_broad():
    parts = xc.parse_address("238 Old Crestwood Dr")
    assert parts["street"] == "OLD CRESTWOOD"
    assert cn.street_where(parts) == "ADRNO=238 AND UPPER(ADRSTR) LIKE 'OLD CRESTWOOD%'"
    assert cn.street_where(parts, broad=True) == "ADRNO=238 AND UPPER(ADRSTR) LIKE 'CRESTWOOD%'"


def test_street_where_never_strips_a_leading_direction_shaped_word():
    """xc.parse_address()'s own _DIRECTIONS set recognizes only an ALREADY-ABBREVIATED leading
    direction ('N') and splits it into parts['direction'] -- a SPELLED-OUT one ('North') is left
    baked into parts['street'] instead, since no sibling verifier's single combined field ever
    needed it split out. An EARLIER version of this module stripped a leading spelled-out
    direction word before querying ADRSTR -- reverted after live-testing caught a real
    regression (see module docstring's THE OTHER NEW WRINKLE): 340 real ADRSTR values on this
    layer genuinely START with "NORTH"/"SOUTH"/"EAST"/"WEST" as part of the street name itself
    (confirmed live, ADRDIR null on every one), so stripping it would have broken matching for
    THOSE real streets. street_where() must pass parts['street'] straight through."""
    spelled = xc.parse_address("238 North Crestwood Dr")
    assert spelled["direction"] == "" and spelled["street"] == "NORTH CRESTWOOD"
    assert cn.street_where(spelled) == "ADRNO=238 AND UPPER(ADRSTR) LIKE 'NORTH CRESTWOOD%'"
    # the genuinely-named case this would have broken: a real New Hanover street (confirmed
    # live: ADRNO=807, ADRSTR='NORTH CAROLINA', ADRSUF='AVE', ADRDIR null) whose own name
    # starts with the same word -- the unmodified primary query matches it directly.
    carolina = xc.parse_address("807 North Carolina Ave")
    assert carolina["street"] == "NORTH CAROLINA"
    assert cn.street_where(carolina) == "ADRNO=807 AND UPPER(ADRSTR) LIKE 'NORTH CAROLINA%'"


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_no_date_gap():
    res = _run(_row("crestwood"), today=_NEAR["crestwood"])
    assert res.verdict == "confirmed"
    c = _comp(res, "238 N Crestwood Dr")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (522500.0, 522500.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == 0
    assert c["deed"] == "006889/001565"
    assert c["match_basis"] == "street+date+price"


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"742 Imaginary Rd" has no parcel on the street query (confirmed live, zero results).
    This module does not attempt a ZIP-based in-county boundary check (see the module
    docstring), so a not-found comp here ALWAYS resolves unresolvable, by design, never a
    refute -- the same conservative choice comps_gaston.py and comps_rutherford.py made for the
    same reason."""
    res = _run(_row("imaginary not found"), today=_NEAR["imaginary not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "742 Imaginary Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_the_broad_fallback_recovers_a_differently_spelled_street():
    """The board text's "Old" qualifier isn't in the county's real ADRSTR="CRESTWOOD" -- the
    primary query (confirmed live: zero rows) misses, and the broad query (longest word only)
    recovers the SAME real parcel comps_new_hanover's own "crestwood" fixture matches directly."""
    res = _run(_row("crestwood broad"), today=_NEAR["crestwood broad"])
    assert res.verdict == "confirmed"
    c = _comp(res, "238 Old Crestwood Dr")
    assert c["status"] == "match"
    assert c["county_price"] == 522500.0
    assert c["match_basis"] == "street_broad+date+price"


def test_the_broad_fallback_also_recovers_a_spelled_out_direction():
    """A DIFFERENT trigger for the same broad-fallback mechanism: the board text spells the
    direction out in full ("North") where the county splits it into its own ADRDIR column and
    stores just "CRESTWOOD" on ADRSTR. The primary query ("NORTH CRESTWOOD%", confirmed live:
    zero rows) misses for the same structural reason "238 Old Crestwood Dr" above does, and the
    SAME unmodified broad fallback (longest word of the street) recovers the identical real
    parcel -- no direction-specific code involved, see module docstring's THE OTHER NEW WRINKLE."""
    res = _run(_row("crestwood spelled out direction"), today=_NEAR["crestwood spelled out direction"])
    assert res.verdict == "confirmed"
    c = _comp(res, "238 North Crestwood Dr")
    assert c["status"] == "match"
    assert c["county_price"] == 522500.0
    assert c["match_basis"] == "street_broad+date+price"


def test_a_multi_candidate_address_is_disambiguated_by_date():
    """"1903 Legare Ct" resolves to TWO real parcels sharing the same house number + street
    name (confirmed live): PARID R06007-004-003-033 (2022-09-01, $495,000, a real recent sale)
    and R06007-004-003-000 (2005-06-02, $0 -- a stale non-sale record). A comp claiming a
    2022-09 sale must date-pin the first and never average or guess between them."""
    res = _run(_row("legare disambiguation"), today=_NEAR["legare disambiguation"])
    assert res.verdict == "confirmed"
    c = _comp(res, "1903 Legare Ct")
    assert c["status"] == "match"
    assert c["candidates"] == 2
    assert c["county_price"] == 495000.0
    assert c["deed_date"] == "2022-09-01"
    assert c["date_gap_days"] == -2
    assert c["match_basis"] == "street+date_pin+date+price"


def test_the_nominal_price_floor_itself():
    """SALE_PRICE is a plain digit STRING on this layer (confirmed live) -- _sale_price() must
    parse the string form, not just a bare float/int."""
    assert cn._sale_price("80") is None
    assert cn._sale_price("4") is None
    assert cn._sale_price("99") is None
    assert cn._sale_price("100") == 100.0
    assert cn._sale_price("522500") == 522500.0
    assert cn._sale_price("0") is None
    assert cn._sale_price("") is None
    assert cn._sale_price(None) is None
    assert cn._sale_price("not a number") is None
    # a comma/dollar-sign-formatted value never occurs on this layer (confirmed live, 0 of
    # 116,021 rows), so this module doesn't strip them -- a stray one is correctly unparsable
    # rather than silently mis-parsed.
    assert cn._sale_price("522,500") is None


def test_sale_date_parses_the_yyyy_mm_dd_string_field():
    assert cn._sale_date("2026-12-01 00:00:00") == date(2026, 12, 1)
    assert cn._sale_date("2026-12-01") == date(2026, 12, 1)   # first 10 chars is all it needs
    assert cn._sale_date(None) is None
    assert cn._sale_date("") is None
    assert cn._sale_date("not a date") is None


def test_sale_date_parses_the_two_known_garbage_year_rows_without_raising():
    """Confirmed live: two rows carry a garbage SALE_DATE year (3025, 2029), both with
    SALE_PRICE='0'. date.fromisoformat() happily parses an absurd-but-in-range year (Python's
    date allows 1-9999) rather than raising -- the resulting date is simply far enough from any
    sane claimed_sold_date that check_comp()'s own date-gap check (unchanged from every sibling)
    rejects it before the price ever matters, belt-and-suspenders with the price being 0 either
    way."""
    assert cn._sale_date("3025-06-24 00:00:00") == date(3025, 6, 24)
    assert cn._sale_date("2029-03-27 00:00:00") == date(2029, 3, 27)


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """One fetcher shared across all 5 rows, the same way one sweep run shares a client across
    every row it checks -- _query()'s own weakref cache is keyed by that CLIENT, not by row, so
    a WHERE repeated across two different board rows is asked of the network only once.
    crestwood: 1 new query (match on the primary street query, "ADRNO=238 AND
    UPPER(ADRSTR) LIKE 'CRESTWOOD%'"). crestwood broad: 1 new query for its own primary ("OLD
    CRESTWOOD", confirmed live empty) -- its broad fallback recomputes the IDENTICAL where
    string "crestwood" already asked above, so it's a cache HIT, not a second network call.
    crestwood spelled out direction: 1 new query for its own primary ("NORTH CRESTWOOD",
    confirmed live empty) -- its broad fallback is the SAME cache hit too. legare: 1 new query
    (2 candidates on the first try, no broad needed). imaginary not found: "IMAGINARY" is a
    single word, so street_where(broad=True) computes the SAME string as
    street_where(broad=False) -- check_comp()'s own `if broad != where` guard correctly skips a
    second, identical query before it would even reach the cache. 1+1+1+1+1 = 5 distinct URLs
    asked of the network, not 7, which is itself evidence the cross-row cache sharing works."""
    f = ReplayFetcher(RESP)
    for name in ("crestwood", "crestwood broad", "crestwood spelled out direction",
                "legare disambiguation", "imaginary not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 5


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "New Hanover", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("crestwood"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "New Hanover", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("crestwood")
    newest = date.fromisoformat(_run(r, today=_NEAR["crestwood"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cn.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cn.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name in ("crestwood", "crestwood broad", "crestwood spelled out direction",
                "legare disambiguation", "imaginary not found"):
        res = _run(_row(name), today=_NEAR[name])
        assert set(res.evidence) <= set(cn._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cn._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob and "cityname" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("crestwood")
    newest = date.fromisoformat(_run(r, today=_NEAR["crestwood"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cn.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cn.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cn.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
