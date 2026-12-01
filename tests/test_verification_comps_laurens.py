"""verifiers/comps_laurens.py: the board's sold comps against Laurens County SC's TaxParcel
ArcGIS layer.

Fixture tests/fixtures/verification/comps_laurens.json.gz: REAL responses of
Pebble/TaxParcel/MapServer/5 captured live on 2026-12-01 (situs + sale columns only, as the
verifier requests them) for: "108 Irby Ave" (exact match, board $235,000 vs county "235,000"),
"104 Maplebrook St" (exact price match, 16-day date gap, well inside tolerance), "419 Academy
St" (exact match both fields), "500 Imaginary Ln" (constructed not-found: no parcel on either
the exact or broad street query), and "312 Stewart Rd" (a REAL parcel whose latest recorded
deed is a $15 nominal-consideration transfer -- Sale_Price "15" -- paired with a constructed
board comp claiming a real $180,000 sale, to exercise the NOMINAL_PRICE_FLOOR filter: the
county's $15 must never be compared as if it were a real price). No network.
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
from foreclosure_scraper.verification.verifiers import comps_laurens as cl

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_laurens.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 1)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cl.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found/nominal logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"108 irby": date(2026, 7, 15), "104 maplebrook": date(2026, 6, 20),
        "419 academy": date(2026, 9, 25), "500 imaginary": date(2026, 4, 15),
        "312 stewart nominal": date(2026, 6, 15)}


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
    for personal in ("Owner", "Name1", "Name2", "Mailing_Address", "Mailing_City_State_ZIP"):
        assert personal not in cols


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_laurens_rows_with_comps_only():
    r = _row("108 irby")
    assert cl.applies(r)
    assert cl.applies({**r, "county": "Laurens County"})
    assert not cl.applies({**r, "county": "Spartanburg"})
    assert not cl.applies({**r, "state": "NC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cl.applies(slim)
    assert not cl.applies({**r, "raw": {"comps": []}})
    assert not cl.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match():
    res = _run(_row("108 irby"), today=_NEAR["108 irby"])
    assert res.verdict == "confirmed"
    c = _comp(res, "108 Irby Ave")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (235000.0, 235000.0)
    assert c["delta"] == 0.0
    assert c["deed"] == "2024/283"
    assert c["match_basis"] == "street+date+price"


def test_a_match_with_a_small_date_gap_inside_tolerance():
    """Board claims 2026-06-04; the county's own deed date is 2026-05-19, 16 days EARLIER
    (negative gap) -- well inside DATE_TOLERANCE_DAYS (45)."""
    res = _run(_row("104 maplebrook"), today=_NEAR["104 maplebrook"])
    assert res.verdict == "confirmed"
    c = _comp(res, "104 Maplebrook St")
    assert c["status"] == "match" and c["date_gap_days"] == -16
    assert (c["board_price"], c["county_price"]) == (163200.0, 163200.0)


def test_another_exact_match():
    res = _run(_row("419 academy"), today=_NEAR["419 academy"])
    assert res.verdict == "confirmed"
    c = _comp(res, "419 Academy St")
    assert c["status"] == "match" and c["date_gap_days"] == 0
    assert (c["board_price"], c["county_price"]) == (115000.0, 115000.0)


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"500 Imaginary Ln" has no parcel on either the exact or broad street query. Unlike
    Henderson/Mecklenburg (which have a situs ZIP/municipality field to decide "confidently
    in-county" and escalate to a hard refute), this layer has NO such field -- so a not-found
    comp here ALWAYS resolves unresolvable, by design, never a refute. This is the single
    biggest behavioral difference from every other comps verifier in this codebase."""
    res = _run(_row("500 imaginary"), today=_NEAR["500 imaginary"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "500 Imaginary Ln")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_nominal_consideration_deed_is_not_compared_as_a_real_price():
    """"312 Stewart Rd" is a REAL Laurens parcel whose latest recorded deed is a $15 nominal
    transfer (a gift/trust/estate transfer, not a market sale -- see the module docstring's
    county-wide measurement: 40%+ of all parcels show this pattern). The board comp here claims
    a real $180,000 sale around the same date the $15 deed was recorded. Without the
    NOMINAL_PRICE_FLOOR filter this would wrongly resolve "mismatch" ($180,000 vs $15) and
    refute a comp that may well be entirely correct -- the real sale the board tracked may not
    even be this layer's current deed at all. Must resolve unresolvable, never mismatch."""
    res = _run(_row("312 stewart nominal"), today=_NEAR["312 stewart nominal"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "312 Stewart Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "no_price_on_record"
    assert c.get("county_price") is None


def test_the_nominal_price_floor_itself():
    assert cl._sale_price("15") is None
    assert cl._sale_price("1") is None
    assert cl._sale_price("5") is None
    assert cl._sale_price("10") is None
    assert cl._sale_price("999") is None
    assert cl._sale_price("1,000") == 1000.0
    assert cl._sale_price("235,000") == 235000.0
    assert cl._sale_price("") is None
    assert cl._sale_price(None) is None
    assert cl._sale_price("not a number") is None


def test_sale_date_parses_the_bare_yyyymmdd_string():
    assert cl._sale_date("20260701") == date(2026, 7, 1)
    assert cl._sale_date("") is None
    assert cl._sale_date(None) is None
    assert cl._sale_date("2026-07-01") is None    # wrong shape for this layer, not a date
    assert cl._sale_date("209901") is None        # wrong length


def test_the_live_verdicts_use_one_query_per_distinct_address():
    f = ReplayFetcher(RESP)
    for name in ("108 irby", "104 maplebrook", "419 academy"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == len(set(f.asked)) == 3     # the per-run cache: never asked twice


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "SC", "county": "Laurens", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("108 irby"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "SC", "county": "Laurens", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("108 irby")
    newest = date.fromisoformat(_run(r, today=_NEAR["108 irby"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name, today in (("108 irby", _NEAR["108 irby"]), ("419 academy", _NEAR["419 academy"]),
                        ("500 imaginary", _NEAR["500 imaginary"])):
        res = _run(_row(name), today=today)
        assert set(res.evidence) <= set(cl._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cl._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("108 irby")
    newest = date.fromisoformat(_run(r, today=_NEAR["108 irby"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cl.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cl.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cl.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
