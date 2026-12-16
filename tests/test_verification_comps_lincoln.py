"""verifiers/comps_lincoln.py: the board's sold comps against Lincoln County NC's own two-
table GIS source (gis.lincolncountync.gov, Tax/Server_OperationalSP/MapServer/6 for situs ->
AKPAR_, Tax/Server_Tables/MapServer/4 "Sales" for sale history by AMPAR == AKPAR_; see the
module docstring for the 2026-12-15 host migration that moved both tables off the dead
arcgisserver.lincolncountync.gov and split sale data onto its own table).

Fixture tests/fixtures/verification/comps_lincoln.json.gz: REAL responses captured live on
2026-12-15 (situs + join-key columns from the Parcels layer, sale price/date/deed columns
from the Sales table, exactly as the verifier requests them) for: "156 Shields Dr" (real
match: AKPAR_ 103722, 3-row sale history, date-pinned to AMSLAM 399000/AMDDATESTR "07/14/2026"
-- a 1-day gap inside tolerance), "2720 Startown Rd" (real exact match, both price and date
identical, 5-row sale history including an unparseable legacy "11/00/1900" row the date-pin
correctly skips), "401 Little St" (3-row sale history including a LATER 08/20/2026 $0/nominal
deed that would have been the ONLY visible row on the old single-latest-deed design -- full
history now correctly finds the exact-matching 04/30/2026 $145,000 row instead; see
test_full_sale_history_finds_the_matching_sale_behind_a_later_deed for the fixed-limitation
story), and "999 Nowhere Ln" (a genuine not-found: zero results on the exact parcel query,
which also equals the broad query since "NOWHERE" is already a single word, so no sales query
is ever made for it). No network.

Lincoln's own 3 real sub-$100 parcels (CROUSE RD $10, W NC 150 BYP $1, BUFFALO SHOALS RD $100)
are all house-number-less roads, so none could pair with a realistic board comp the way
Gaston's "417 Costner School Rd" did -- the NOMINAL_PRICE_FLOOR itself is covered by a pure
unit test instead (test_the_nominal_price_floor_itself), same assertions as every sibling
module, no live fixture needed for that one.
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
from foreclosure_scraper.verification.verifiers import comps_lincoln as cl

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_lincoln.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 1)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cl.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found/date-gap logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"shields": date(2026, 7, 20), "startown": date(2026, 5, 14),
        "little later-sale": date(2026, 5, 7), "nowhere not found": date(2026, 1, 3)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cl)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cl.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cl.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cl.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cl.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cl._FIELDS.split(","))
    for personal in ("NAME1", "NAME2", "ADDRESS1", "ADDRESS2", "CITY", "STATE", "ZIP",
                     "COOWNERID", "OWNERID"):
        assert personal not in cols


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_lincoln_rows_with_comps_only():
    r = _row("shields")
    assert cl.applies(r)
    assert cl.applies({**r, "county": "Lincoln County"})
    assert not cl.applies({**r, "county": "Gaston"})
    assert not cl.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cl.applies(slim)
    assert not cl.applies({**r, "raw": {"comps": []}})
    assert not cl.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_a_small_date_gap_inside_tolerance():
    res = _run(_row("shields"), today=_NEAR["shields"])
    assert res.verdict == "confirmed"
    c = _comp(res, "156 Shields Dr")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (399000.0, 399000.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == 1
    assert c["deed"] == "3520/74"
    # "+sale_pin": one confidently-identified parcel (AKPAR_ 103722), date-pinned among its
    # OWN 3-row sale history (2021/2023/2026) to the row closest to the comp's claimed date --
    # not "+date_pin" (that marks genuine multi-parcel identification uncertainty; see
    # check_comp's own comment). Still eligible for a hard mismatch verdict if the price had
    # differed.
    assert c["match_basis"] == "street+sale_pin+date+price"


def test_an_exact_match_on_both_fields():
    res = _run(_row("startown"), today=_NEAR["startown"])
    assert res.verdict == "confirmed"
    c = _comp(res, "2720 Startown Rd")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (93000.0, 93000.0)
    assert c["date_gap_days"] == 0
    assert c["deed"] == "3501/464"


def test_full_sale_history_finds_the_matching_sale_behind_a_later_deed():
    """"401 Little St" (AKPAR_ 106648) carries 3 real sale-history rows: 04/30/2026 $145,000
    (the board's claimed sale, exact match), 06/14/2023 $0, and a LATER 08/20/2026 $0
    (nominal/no-price) deed -- 112 days after the claim. On the OLD single-latest-deed design
    (pre host-migration, see the module docstring) only that latest 08/20/2026 row was
    visible, so this comp read as a 112-day date gap against a $0 price and correctly resolved
    `unresolvable`/`later_sale_on_record` rather than a false mismatch -- the SAME "only the
    latest deed" limitation every comps verifier in this vein guards against. With the FULL
    sale history now visible, date-pinning against the comp's claimed date correctly finds the
    04/30/2026 row instead (gap 0), and this comp now resolves a genuine `match`: the
    migration fixed the limitation, it didn't just relocate the same guard."""
    res = _run(_row("little later-sale"), today=_NEAR["little later-sale"])
    assert res.verdict == "confirmed"
    c = _comp(res, "401 Little St")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (145000.0, 145000.0)
    assert c["date_gap_days"] == 0
    assert c["deed"] == "3499/590"
    # Still picked via sale-history disambiguation (3 candidate rows for one parcel), not a
    # street collision -- "+sale_pin", same as the shields case above.
    assert c["match_basis"] == "street+sale_pin+date+price"


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"999 Nowhere Ln" has no parcel on either the exact or broad street query. This module
    does not attempt a ZIP-based in-county boundary check (see the module docstring), so a
    not-found comp here ALWAYS resolves unresolvable, by design, never a refute."""
    res = _run(_row("nowhere not found"), today=_NEAR["nowhere not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "999 Nowhere Ln")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_a_claimed_sale_with_no_matching_history_entry_is_unresolvable():
    """The date-gap guard is unchanged code, now applied to the date-PINNED (nearest)
    history row rather than a single latest-deed row: even with full sale history visible,
    a comp whose claimed date is nowhere near any recorded sale still correctly resolves
    unresolvable, not a false mismatch against an unrelated sale. Synthetic (a real
    always-missing example is hard to construct on purpose): one parcel, one sale-history row
    dated far from the comp's claim."""
    row = {"state": "NC", "county": "Lincoln", "raw": {"comps": [
        {"address": "77 Synthetic Rd", "sold_price": 200000.0, "sold_date": "2026-06-01"}]}}
    parts = xc.parse_address("77 Synthetic Rd")
    where = cl.street_where(parts)
    parcel_resp = {"features": [{"attributes": {"AKPAR_": "99999",
                                                 "PHYSICALADDR": "77 SYNTHETIC RD"}}]}
    sales_resp = {"features": [{"attributes": {"AMSLAM": 200000, "AMDBOK": "1", "AMDPGE": "1",
                                               "AMDDATESTR": "01/01/2015"}}]}
    f = ReplayFetcher({cl.parcel_query_url(where): json.dumps(parcel_resp),
                       cl.sales_query_url("99999"): json.dumps(sales_resp)})
    res = _run(row, f, today=date(2026, 6, 5))
    assert res.verdict == "unconfirmed"
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "claimed_sale_not_recorded"
    # county_price IS extracted (the one sale-history row has a real $200,000, non-nominal
    # price) -- the date-gap check fires first regardless and short-circuits before any
    # price COMPARISON happens, which is the actual guard being exercised here.
    assert c["county_price"] == 200000.0
    assert c["date_gap_days"] < 0


def test_the_nominal_price_floor_itself():
    assert cl._sale_price(10.0) is None
    assert cl._sale_price(1.0) is None
    assert cl._sale_price(99.0) is None
    assert cl._sale_price(100.0) == 100.0
    assert cl._sale_price(399000.0) == 399000.0
    assert cl._sale_price(0.0) is None
    assert cl._sale_price(None) is None
    assert cl._sale_price("not a number") is None


def test_sale_date_parses_the_slash_delimited_string_field():
    assert cl._sale_date("07/14/2026") == date(2026, 7, 14)
    assert cl._sale_date("5/7/2026") == date(2026, 5, 7)
    assert cl._sale_date(None) is None
    assert cl._sale_date("") is None
    assert cl._sale_date("not a date") is None
    assert cl._sale_date(1789617600000) is None   # epoch-ms (another county's shape): rejected


def test_the_live_verdicts_use_one_query_per_distinct_address_and_parcel():
    """Each of the 4 fixture addresses parses to a single-word street (SHIELDS, STARTOWN,
    LITTLE, NOWHERE), so street_where(broad=True) always computes the SAME string as
    street_where(broad=False) -- check_comp()'s own `if broad != where` guard correctly
    skips the redundant second query. Two-table design: a FOUND address costs 2 queries
    (1 parcel lookup + 1 sales-history lookup for its one AKPAR_); a NOT-found address costs
    just 1 (no parcel means no AKPAR_ to look up sales for). shields/startown/little (found)
    + nowhere (not found) = 2+2+2+1 = 7, not the single-table design's 4."""
    f = ReplayFetcher(RESP)
    for name in ("shields", "startown", "little later-sale", "nowhere not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 7


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Lincoln", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("shields"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Lincoln", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("shields")
    newest = date.fromisoformat(_run(r, today=_NEAR["shields"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name in ("shields", "startown", "little later-sale", "nowhere not found"):
        res = _run(_row(name), today=_NEAR[name])
        assert set(res.evidence) <= set(cl._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cl._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("shields")
    newest = date.fromisoformat(_run(r, today=_NEAR["shields"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cl.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cl.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
