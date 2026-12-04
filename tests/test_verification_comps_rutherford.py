"""verifiers/comps_rutherford.py: the board's sold comps against Rutherford County NC's own
MapMetricsServiceRutherford/MapServer/3 ("SALES_FINAL") ArcGIS layer -- a sibling of the dead
layer 6 ("Parcel Polygons") enrichment_arcgis.py already registers, never referenced elsewhere
in this codebase.

Fixture tests/fixtures/verification/comps_rutherford.json.gz: REAL responses captured live on
2026-12-04 (situs + sale columns only, as the verifier requests them) for: "106 Stillwater Trl"
(real match, board $235,000 vs county PRICE 235000, SALE_DATE 2026-10-30, Revenue_Stamp 470 --
470*500=235000 exactly, a 2-day date gap inside tolerance), and "742 Imaginary Rd" (a
constructed not-found address, confirmed live to return zero results on this layer). No network.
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
from foreclosure_scraper.verification.verifiers import comps_rutherford as cr

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_rutherford.json.gz")
    .read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 4)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cr.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"stillwater": date(2026, 11, 3), "imaginary not found": date(2026, 10, 17)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cr)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cr.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cr.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cr.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cr.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cr._FIELDS.split(","))
    for personal in ("OWNER", "OWNER_NAME", "MAILING_ADDR", "MAIL_ADDR", "TAXPAYER"):
        assert personal not in cols


def test_this_layer_is_not_the_one_enrichment_arcgis_registers():
    """The registered layer (MapServer/6, Parcel Polygons) has no address/price/date field --
    this module deliberately uses a different sibling layer (MapServer/3, SALES_FINAL) on the
    same service. Guard against someone "fixing" this back to the dead layer."""
    assert cr.LAYER.endswith("/MapServer/3")
    assert "/MapServer/6" not in cr.LAYER


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_rutherford_rows_with_comps_only():
    r = _row("stillwater")
    assert cr.applies(r)
    assert cr.applies({**r, "county": "Rutherford County"})
    assert not cr.applies({**r, "county": "Buncombe"})
    assert not cr.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cr.applies(slim)
    assert not cr.applies({**r, "raw": {"comps": []}})
    assert not cr.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_a_small_date_gap_inside_tolerance():
    res = _run(_row("stillwater"), today=_NEAR["stillwater"])
    assert res.verdict == "confirmed"
    c = _comp(res, "106 Stillwater Trl")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (235000.0, 235000.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == -2
    assert c["deed"] == "2108/2311"
    assert c["match_basis"] == "street+date+price+stamps"


def test_the_excise_stamp_cross_check_confirms_the_price():
    """Revenue_Stamp * 500 (NC's $1-per-$500 excise tax, the same constant comps_buncombe.py
    uses) must equal the recorded price for "stamps" to appear in match_basis -- confirmed live
    2026-12-04: 470 * 500 == 235000 exactly."""
    res = _run(_row("stillwater"), today=_NEAR["stillwater"])
    c = _comp(res, "106 Stillwater Trl")
    assert c["county_stamps"] == 470.0
    assert c["stamps_price"] == 235000
    assert "stamps" in c["match_basis"]


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"742 Imaginary Rd" has no parcel on the street query (confirmed live, zero results).
    This module does not attempt a ZIP-based in-county boundary check (see the module
    docstring), so a not-found comp here ALWAYS resolves unresolvable, by design, never a
    refute -- the same conservative choice comps_gaston.py and comps_laurens.py made for the
    same reason."""
    res = _run(_row("imaginary not found"), today=_NEAR["imaginary not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "742 Imaginary Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_the_nominal_price_floor_itself():
    assert cr._sale_price(80.0) is None
    assert cr._sale_price(4.0) is None
    assert cr._sale_price(99.0) is None
    assert cr._sale_price(100.0) == 100.0
    assert cr._sale_price(235000.0) == 235000.0
    assert cr._sale_price(0.0) is None
    assert cr._sale_price(None) is None
    assert cr._sale_price("not a number") is None


def test_sale_date_parses_the_epoch_millisecond_field():
    assert cr._sale_date(1793318400000) == date(2026, 10, 30)
    assert cr._sale_date(None) is None
    assert cr._sale_date(0) is None
    assert cr._sale_date("not a number") is None


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """stillwater: 1 query (match on first try). "742 Imaginary Rd" parses to a single-word
    street "IMAGINARY" -- street_where(broad=True) computes the SAME string as
    street_where(broad=False) (max() of a one-word split is that word itself).
    check_comp()'s own `if broad != where` guard correctly skips the second query rather than
    re-asking an identical URL. 2 total, not 3."""
    f = ReplayFetcher(RESP)
    for name in ("stillwater", "imaginary not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 2


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Rutherford", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("stillwater"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Rutherford", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("stillwater")
    newest = date.fromisoformat(_run(r, today=_NEAR["stillwater"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cr.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cr.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name, today in (("stillwater", _NEAR["stillwater"]),
                        ("imaginary not found", _NEAR["imaginary not found"])):
        res = _run(_row(name), today=today)
        assert set(res.evidence) <= set(cr._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cr._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("stillwater")
    newest = date.fromisoformat(_run(r, today=_NEAR["stillwater"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cr.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cr.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cr.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
