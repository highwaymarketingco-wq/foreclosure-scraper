"""verifiers/comps_berkeley.py: the board's sold comps against Berkeley County SC's own
gis.berkeleycountysc.gov internet/MapServer/4 ArcGIS layer -- the SAME layer parcel_cache.py and
gis_fill.py already reference for a different job (owner/value correction), reused here only
after independently confirming it carries situs/price/date/deed fields usable for comps.

Fixture tests/fixtures/verification/comps_berkeley.json.gz: REAL responses captured live on
2026-12-04 (situs + sale columns only, as the verifier requests them) for three REAL board
comps/addresses: "3 Tommy Cir" (real match, board $269,325 vs county SalePrice 269325.0,
SaleDate 2026-06-11, a 1-day date gap inside tolerance), "601 Levee Dr" (a genuine
realtor.com-sourced board sale at $290,000, but this parcel's LATEST recorded deed on the
county's layer is a $550 nominal re-transfer, SaleDate 2026-06-04 -- the exact landmine
NOMINAL_PRICE_FLOOR exists to catch, hit here with real data, not a hypothetical), and "8888
Fabricated Rd" (a constructed not-found address, confirmed live to return zero results on this
layer). No network.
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
from foreclosure_scraper.verification.verifiers import comps_berkeley as cb

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_berkeley.json.gz")
    .read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 4)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cb.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found/floor logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"tommy": date(2026, 6, 14), "levee nominal landmine": date(2026, 5, 22),
        "fabricated not found": date(2026, 10, 3)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cb)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cb.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cb.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cb.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cb.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cb._FIELDS.split(","))
    for personal in ("OwnerName", "CareOf", "StreetAddress1", "StreetAddress2", "City",
                     "StateProvince", "Zip", "TAXPAYER"):
        assert personal not in cols


def test_this_is_the_layer_already_registered_for_a_different_job():
    """Not a new discovery -- parcel_cache.py's PARCEL_LAYERS["Berkeley"] and gis_fill.py's own
    Berkeley entry already point at this exact layer for owner/value correction. This module
    reuses it for comps only after independently confirming (see module docstring) that its
    situs/price/date/deed fields are usable for that different job."""
    assert cb.LAYER.endswith("/MapServer/4")
    assert "gis.berkeleycountysc.gov" in cb.LAYER


def test_nominal_price_floor_is_not_the_negligible_case_value():
    """Guard against someone "fixing" this back down to Gaston's/Rutherford's 100.0 -- which is
    itself inside Berkeley's own nominal cluster (173 real parcels sold for exactly $100; see
    the module docstring and test_the_nominal_price_floor_itself below)."""
    assert cb.NOMINAL_PRICE_FLOOR == 1000.0
    assert cb.NOMINAL_PRICE_FLOOR != 100.0


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_berkeley_rows_with_comps_only():
    r = _row("tommy")
    assert cb.applies(r)
    assert cb.applies({**r, "county": "Berkeley County"})
    assert not cb.applies({**r, "county": "Charleston"})
    assert not cb.applies({**r, "state": "NC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cb.applies(slim)
    assert not cb.applies({**r, "raw": {"comps": []}})
    assert not cb.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_a_small_date_gap_inside_tolerance():
    res = _run(_row("tommy"), today=_NEAR["tommy"])
    assert res.verdict == "confirmed"
    c = _comp(res, "3 Tommy Cir")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (269325.0, 269325.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == -1
    assert c["deed"] == "5611/632"
    assert c["match_basis"] == "street+date+price"


def test_the_nominal_price_floor_catches_a_real_landmine_not_a_false_mismatch():
    """"601 Levee Dr" is a genuine, realtor.com-sourced $290,000 board sale (2026-05-20) --
    but this parcel's LATEST recorded deed on the county's layer (the only one this layer ever
    shows per parcel, same single-deed limitation as every other county's layer) is a $550
    nominal re-transfer 15 days later. Without NOMINAL_PRICE_FLOOR this would either falsely
    match (it does not: 550 != 290000) or, worse, falsely REFUTE a perfectly good sale as
    "price drift". The floor must instead read it as no real price on record at all."""
    res = _run(_row("levee nominal landmine"), today=_NEAR["levee nominal landmine"])
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comp_resolvable"
    c = _comp(res, "601 Levee Dr")
    assert c["status"] == "unresolvable" and c["reason"] == "no_price_on_record"
    assert c["board_price"] == 290000.0
    assert "county_price" not in c          # floored to None, omitted by the evidence whitelist
    assert c["deed"] == "5616/574"
    assert c["date_gap_days"] == 15
    assert res.evidence["comps_mismatched"] == 0    # never a false refute
    assert res.evidence["comps_matched"] == 0       # never a false match either


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"8888 Fabricated Rd" has no parcel on the street query (confirmed live, zero results).
    This module does not attempt a ZIP-based in-county boundary check (see the module
    docstring), so a not-found comp here ALWAYS resolves unresolvable, by design, never a
    refute -- the same conservative choice comps_gaston.py/comps_laurens.py/
    comps_rutherford.py made for the same reason."""
    res = _run(_row("fabricated not found"), today=_NEAR["fabricated not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "8888 Fabricated Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_the_nominal_price_floor_itself():
    """Every value here is a REAL one live-confirmed 2026-12-04 (see module docstring): $5 is
    the single most common nominal value on this layer (21,635 parcels), not $1 or $100 as a
    first scouting pass assumed; $550 is the previously-unscoped third cluster (31 parcels
    all-time, 7 of them inside the last 180 days, two of them real board comps -- see
    test_the_nominal_price_floor_catches_a_real_landmine_not_a_false_mismatch above); $1,000 is
    exactly where bulk genuine recent-sale data resumes (3,183 of 3,190 non-nominal recent
    sales); $269,325 is "3 Tommy Cir"'s own real recorded price."""
    assert cb._sale_price(1.0) is None        # real: 3,667 parcels county-wide
    assert cb._sale_price(5.0) is None        # real: 21,635 parcels -- the dominant value
    assert cb._sale_price(10.0) is None       # real: 6,955 parcels
    assert cb._sale_price(15.0) is None       # real: 56 parcels
    assert cb._sale_price(100.0) is None      # real: 173 parcels -- Gaston's/Rutherford's own
                                               # floor value would wrongly accept this
    assert cb._sale_price(550.0) is None      # real: the third, previously-unscoped cluster
    assert cb._sale_price(999.0) is None      # just under the chosen floor
    assert cb._sale_price(1000.0) == 1000.0   # the floor itself
    assert cb._sale_price(269325.0) == 269325.0   # a real genuine sale (3 Tommy Cir)
    assert cb._sale_price(0.0) is None
    assert cb._sale_price(None) is None
    assert cb._sale_price("not a number") is None


def test_sale_date_parses_the_epoch_millisecond_field():
    assert cb._sale_date(1781136000000) == date(2026, 6, 11)
    assert cb._sale_date(None) is None
    assert cb._sale_date(0) is None
    assert cb._sale_date("not a number") is None


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """tommy: 1 query (match on first try). levee: 1 query (found on first try, floored after).
    "8888 Fabricated Rd" parses to a single-word street "FABRICATED" -- street_where(broad=True)
    computes the SAME string as street_where(broad=False) (max() of a one-word split is that
    word itself). check_comp()'s own `if broad != where` guard correctly skips the second query
    rather than re-asking an identical URL. 3 total, not 4."""
    f = ReplayFetcher(RESP)
    for name in ("tommy", "levee nominal landmine", "fabricated not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 3


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "SC", "county": "Berkeley", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("tommy"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "SC", "county": "Berkeley", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("tommy")
    newest = date.fromisoformat(_run(r, today=_NEAR["tommy"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cb.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cb.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name in ("tommy", "levee nominal landmine", "fabricated not found"):
        res = _run(_row(name), today=_NEAR[name])
        assert set(res.evidence) <= set(cb._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cb._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("tommy")
    newest = date.fromisoformat(_run(r, today=_NEAR["tommy"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cb.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cb.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cb.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
