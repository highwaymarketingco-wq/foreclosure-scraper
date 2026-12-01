"""verifiers/comps_gaston.py: the board's sold comps against Gaston County NC's own
PublicGIS/Parcels ArcGIS layer (FeatureServer/11, the county's own service, not the thinner
City-of-Gastonia mirror).

Fixture tests/fixtures/verification/comps_gaston.json.gz: REAL responses captured live on
2026-12-01 (situs + sale columns only, as the verifier requests them) for: "1618 Heatherloch
Dr" (real match, board $60,000 vs county SALESAMT 60000.0, SALEDATE 2026-09-17 -- a 2-day gap
inside tolerance), "617 E 8th Ave" (real not-found: zero results on both the exact and broad
street query, a genuine board comp this layer simply doesn't carry), and "417 Costner School
Rd" (a REAL Gaston parcel whose latest recorded deed is a $80.0 nominal-consideration transfer
-- paired with a constructed board comp claiming a real $175,000 sale near the same date, to
exercise NOMINAL_PRICE_FLOOR). No network.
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
from foreclosure_scraper.verification.verifiers import comps_gaston as cg

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_gaston.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 1)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cg.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found/nominal logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"heatherloch": date(2026, 9, 25), "8th ave not found": date(2026, 9, 1),
        "costner nominal": date(2018, 12, 25)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cg)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cg.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cg.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cg.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cg.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cg._FIELDS.split(","))
    for personal in ("CURR_NAME1", "CURR_NAME2", "CURR_ADDR1", "CURR_ADDR2", "CURR_CITY",
                     "CURR_STATE", "CURR_ZIPCODE", "JAN1_NAME1", "PRVYRNAME1", "PRVYRNAME2"):
        assert personal not in cols


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_gaston_rows_with_comps_only():
    r = _row("heatherloch")
    assert cg.applies(r)
    assert cg.applies({**r, "county": "Gaston County"})
    assert not cg.applies({**r, "county": "Mecklenburg"})
    assert not cg.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cg.applies(slim)
    assert not cg.applies({**r, "raw": {"comps": []}})
    assert not cg.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_a_small_date_gap_inside_tolerance():
    res = _run(_row("heatherloch"), today=_NEAR["heatherloch"])
    assert res.verdict == "confirmed"
    c = _comp(res, "1618 Heatherloch Dr")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (60000.0, 60000.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == 2
    assert c["deed"] == "5670/1150"
    assert c["match_basis"] == "street+date+price"


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"617 E 8th Ave" has no parcel on either the exact or broad street query. This module
    does not attempt a ZIP-based in-county boundary check (see the module docstring), so a
    not-found comp here ALWAYS resolves unresolvable, by design, never a refute -- the same
    conservative choice comps_laurens.py made for the same reason."""
    res = _run(_row("8th ave not found"), today=_NEAR["8th ave not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "617 E 8th Ave")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_nominal_consideration_deed_is_not_compared_as_a_real_price():
    """"417 Costner School Rd" is a REAL Gaston parcel whose latest recorded deed is an $80.00
    nominal transfer (not a market sale). The board comp here claims a real $175,000 sale
    around the same date the $80 deed was recorded. Without NOMINAL_PRICE_FLOOR this would
    wrongly resolve "mismatch" ($175,000 vs $80) and refute a comp that may well be correct --
    the real sale the board tracked may not even be this layer's current deed at all. Must
    resolve unresolvable, never mismatch."""
    res = _run(_row("costner nominal"), today=_NEAR["costner nominal"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "417 Costner School Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "no_price_on_record"
    assert c.get("county_price") is None


def test_the_nominal_price_floor_itself():
    assert cg._sale_price(80.0) is None
    assert cg._sale_price(4.0) is None
    assert cg._sale_price(99.0) is None
    assert cg._sale_price(100.0) == 100.0
    assert cg._sale_price(60000.0) == 60000.0
    assert cg._sale_price(0.0) is None
    assert cg._sale_price(None) is None
    assert cg._sale_price("not a number") is None


def test_sale_date_parses_the_epoch_millisecond_field():
    assert cg._sale_date(1789617600000) == date(2026, 9, 17)
    assert cg._sale_date(None) is None
    assert cg._sale_date(0) is None
    assert cg._sale_date("not a number") is None


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """heatherloch: 1 query (match on first try). "617 E 8th Ave" parses to street="8TH"
    (the direction "E" is its own separate field, not part of street) -- a single word, so
    street_where(broad=True) computes the SAME string as street_where(broad=False) (max() of
    a one-word split is that word itself). check_comp()'s own `if broad != where` guard
    correctly skips the second query rather than re-asking an identical URL -- confirmed via
    xc.parse_address('617 E 8th Ave') directly. 2 total, not 3."""
    f = ReplayFetcher(RESP)
    for name in ("heatherloch", "8th ave not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 2


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Gaston", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("heatherloch"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Gaston", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("heatherloch")
    newest = date.fromisoformat(_run(r, today=_NEAR["heatherloch"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cg.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cg.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name, today in (("heatherloch", _NEAR["heatherloch"]),
                        ("8th ave not found", _NEAR["8th ave not found"])):
        res = _run(_row(name), today=today)
        assert set(res.evidence) <= set(cg._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cg._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("heatherloch")
    newest = date.fromisoformat(_run(r, today=_NEAR["heatherloch"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cg.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cg.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cg.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
