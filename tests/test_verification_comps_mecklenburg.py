"""verifiers/comps_mecklenburg.py: the board's sold comps against Mecklenburg's CAMA
ownership/values layer.

Fixture tests/fixtures/verification/comps_mecklenburg.json.gz: REAL responses of
TaxParcel_Camaownershipvalues/FeatureServer/0 captured live on 2026-12-01 (situs + sale
columns only, as the verifier requests them) for three real-shaped comps: "421 Dawn Cir"
(a genuine match, board $149,900 vs county $150,000), "1221 Salem Dr" (an exact match,
$1,000,000 both sides), and "42 Fakestreet Ave" (a genuine not-found: no parcel at that
address and no deed anywhere in the county near its claimed price/date). No network."""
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
from foreclosure_scraper.verification.verifiers import comps_mecklenburg as cm

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_mecklenburg.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 1)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cm.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date (2026-12-01) -- tests
#: whose point is match/not_found/mismatch logic (not staleness itself) pass a `today` close
#: to the comp's own sold_date instead of the module TODAY, so FRESHNESS_WINDOW_DAYS (180)
#: never turns an unrelated test's expected verdict into "stale".
#: "42 fakestreet"'s sold_date is 2026-01-01; its not_found path only refutes once the sale is
#: at least RECORDING_LAG_DAYS (90) old (so a brand-new address simply not on the layer yet
#: doesn't falsely refute) -- 2026-04-15 is ~104 days later, inside the 180-day freshness
#: window but past the recording lag.
_NEAR = {"421 dawn": date(2026, 6, 10), "1221 salem": date(2026, 4, 20),
        "42 fakestreet": date(2026, 4, 15)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cm)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cm.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cm.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cm.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cm.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cm._FIELDS.split(","))
    for personal in ("full_owner_name", "txt_mailaddr1", "txt_mailaddr2", "txt_city",
                      "txt_state", "nme_ownerlastname", "nme_ownerfirstname"):
        assert personal not in cols


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_mecklenburg_rows_with_comps_only():
    r = _row("421 dawn")
    assert cm.applies(r)
    assert cm.applies({**r, "county": "Mecklenburg County"})
    assert not cm.applies({**r, "county": "Buncombe"})
    assert not cm.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cm.applies(slim)
    assert not cm.applies({**r, "raw": {"comps": []}})
    assert not cm.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_a_real_match_with_an_abbreviation_difference():
    """Board comp "421 Dawn Cir" vs the county's own "421 DAWN CR CHARLOTTE NC" -- confirms
    matching works when the board and county spell the street suffix differently, since this
    layer has no separate StreetType column to match on at all (unlike Buncombe)."""
    res = _run(_row("421 dawn"), today=_NEAR["421 dawn"])
    assert res.verdict == "confirmed"
    c = _comp(res, "421 Dawn Cir")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (149900.0, 150000.0)
    assert c["delta_pct"] == 0.1
    assert c["municipality"] == "CHARLOTTE"
    assert c["match_basis"] == "street+date+price"


def test_an_exact_price_match():
    res = _run(_row("1221 salem"), today=_NEAR["1221 salem"])
    assert res.verdict == "confirmed"
    c = _comp(res, "1221 Salem Dr")
    assert c["status"] == "match" and (c["board_price"], c["county_price"]) == (1000000.0, 1000000.0)
    assert c["delta"] == 0.0


def test_a_genuine_not_found_refutes():
    """"42 Fakestreet Ave" is on neither the street query, its broad retry, nor a county-wide
    price/date search -- a real not_found, not a placeholder or border-city case."""
    res = _run(_row("42 fakestreet"), today=_NEAR["42 fakestreet"])
    assert res.verdict == "refuted" and res.evidence["reason"] == "comp_not_on_county_record"
    c = _comp(res, "42 Fakestreet Ave")
    assert c["status"] == "not_found" and c["reason"] == "no_parcel_and_no_such_sale"
    assert c["county_sales_matching"] == 0


def test_the_live_verdicts_use_one_query_per_distinct_address():
    f = ReplayFetcher(RESP)
    for name in ("421 dawn", "1221 salem"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == len(set(f.asked)) == 2     # the per-run cache: never asked twice


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Mecklenburg", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_not_found_outside_known_municipalities_decides_nothing():
    """A comp whose address has no parcel AND no recognizable in-county city never refutes --
    it might be another county's parcel just over the line."""
    row = {"state": "NC", "county": "Mecklenburg", "raw": {"comps": [
        {"address": "100 Somewhere Rd", "sold_price": 400000.0, "sold_date": "2026-01-01",
         "city": "Rock Hill"}]}}
    empty = json.dumps({"features": []})
    parts = xc.parse_address("100 Somewhere Rd")
    f = ReplayFetcher({cm.query_url(cm.street_where(parts)): empty,
                       cm.query_url(cm.street_where(parts, broad=True)): empty})
    res = _run(row, f, today=date(2026, 1, 3))
    assert res.verdict == "unconfirmed"
    assert res.evidence["comps"][0]["reason"] == "not_found_border_or_unknown_city"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("421 dawn"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Mecklenburg", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("421 dawn")
    newest = date.fromisoformat(_run(r).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cm.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cm.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name in ("421 dawn", "1221 salem", "42 fakestreet"):
        res = _run(_row(name), today=_NEAR[name])
        assert set(res.evidence) <= set(cm._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cm._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        # "ownershipvalues" (the layer's own name) legitimately contains "owner" -- check for
        # the personal-data field names themselves, not the substring "owner" on its own.
        assert "mailaddr" not in blob and "ownerlastname" not in blob and "ownerfirstname" not in blob


def test_a_refuted_comp_set_removes_no_scorer_signal():
    res = _run(_row("42 fakestreet"), today=_NEAR["42 fakestreet"])
    rec = {**res.to_dict(), "governs": list(cm.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cm.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "refuted"}
