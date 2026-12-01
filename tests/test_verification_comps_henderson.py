"""verifiers/comps_henderson.py: the board's sold comps against Henderson County NC's Parcels
ArcGIS layer.

Fixture tests/fixtures/verification/comps_henderson.json.gz: REAL responses of
Parcels/FeatureServer/0 captured live on 2026-12-01 (situs + sale columns only, as the
verifier requests them) for three real-shaped comps: "923 5th Ave" (a genuine exact match,
board $450,000 vs county $450,000, county address carries a trailing "W" directional the
board's comp lacks), "204 Oak Grove Rd" (an exact match, $355,000 both sides), and "500
Imaginary Ln" (a genuine not-found: no parcel at that address and no deed anywhere in the
county near its claimed price/date -- the 10 nearest-price results on record span 2007-2026,
but the closest in TIME, 1178 Gilliam Mountain Rd on 2025-12-08, is still 83 days from the
comp's claimed 2026-03-01 sale, past DATE_TOLERANCE_DAYS (45); an earlier attempt at a claimed
2026-01-01 sale was only 24 days from that same real sale and correctly resolved
"unresolvable" instead of a clean refute -- moved the claimed date to actually test the clean
not-found path). No network."""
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
from foreclosure_scraper.verification.verifiers import comps_henderson as ch

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_henderson.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 1)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(ch.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date (2026-12-01) -- tests
#: whose point is match/not_found logic (not staleness itself) pass a `today` close to the
#: comp's own sold_date instead of the module TODAY, same discipline as comps_mecklenburg.py's
#: own tests. "500 imaginary"'s sold_date is 2026-01-01; its not_found path only refutes once
#: the sale is at least RECORDING_LAG_DAYS (90) old -- 2026-06-15 is ~106 days later, inside
#: the 180-day freshness window but past the recording lag.
_NEAR = {"923 5th ave": date(2026, 8, 10), "204 oak grove": date(2026, 8, 1),
        "500 imaginary": date(2026, 6, 15)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(ch)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert ch.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert ch.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert ch.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert ch.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(ch._FIELDS.split(","))
    for personal in ("PROPERTY_OWNER", "OWNER_MAIL_1", "OWNER_MAIL_2", "OWNER_MAIL_3",
                      "OWNER_MAIL_CITY", "OWNER_MAIL_STATE", "OWNER_MAIL_ZIP", "PHYADDR_CITY"):
        assert personal not in cols


def test_border_zips_are_excluded_from_the_confident_allowlist():
    """28704 (Arden) and 28732 (Fletcher) reach into Buncombe/Madison -- documented border
    ZIPs, deliberately not trusted as confidently Henderson's alone."""
    assert "28704" not in ch.HENDERSON_ZIPS
    assert "28732" not in ch.HENDERSON_ZIPS


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_henderson_rows_with_comps_only():
    r = _row("923 5th ave")
    assert ch.applies(r)
    assert ch.applies({**r, "county": "Henderson County"})
    assert not ch.applies({**r, "county": "Buncombe"})
    assert not ch.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not ch.applies(slim)
    assert not ch.applies({**r, "raw": {"comps": []}})
    assert not ch.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_a_real_match_with_a_directional_suffix_difference():
    """Board comp "923 5th Ave" vs the county's own "923 5TH AVE W" -- confirms matching works
    when the county's LOCATION_ADDR carries a trailing directional the board's comp lacks,
    since this layer has no separate column to match the suffix against at all."""
    res = _run(_row("923 5th ave"), today=_NEAR["923 5th ave"])
    assert res.verdict == "confirmed"
    c = _comp(res, "923 5th Ave")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (450000.0, 450000.0)
    assert c["delta"] == 0.0
    assert c["zip"] == "28739"
    assert c["match_basis"] == "street+date+price"


def test_an_exact_price_match():
    res = _run(_row("204 oak grove"), today=_NEAR["204 oak grove"])
    assert res.verdict == "confirmed"
    c = _comp(res, "204 Oak Grove Rd")
    assert c["status"] == "match" and (c["board_price"], c["county_price"]) == (355000.0, 355000.0)
    assert c["delta"] == 0.0
    assert c["zip"] == "28726"


def test_a_genuine_not_found_refutes():
    """"500 Imaginary Ln" is on neither the street query nor a county-wide price/date search --
    a real not_found, not a placeholder or border-zip case. The 10 nearest-price results on
    record are all years away from the claimed date, so none counts as a match elsewhere."""
    res = _run(_row("500 imaginary"), today=_NEAR["500 imaginary"])
    assert res.verdict == "refuted" and res.evidence["reason"] == "comp_not_on_county_record"
    c = _comp(res, "500 Imaginary Ln")
    assert c["status"] == "not_found" and c["reason"] == "no_parcel_and_no_such_sale"
    assert c["county_sales_matching"] == 0


def test_the_live_verdicts_use_one_query_per_distinct_address():
    f = ReplayFetcher(RESP)
    for name in ("923 5th ave", "204 oak grove"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == len(set(f.asked)) == 2     # the per-run cache: never asked twice


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Henderson", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_not_found_outside_known_zips_decides_nothing():
    """A comp whose address has no parcel AND no recognizable in-county ZIP never refutes --
    it might be another county's parcel just over the line."""
    row = {"state": "NC", "county": "Henderson", "raw": {"comps": [
        {"address": "100 Somewhere Rd", "sold_price": 400000.0, "sold_date": "2026-01-01"}]}}
    empty = json.dumps({"features": []})
    parts = xc.parse_address("100 Somewhere Rd")
    f = ReplayFetcher({ch.query_url(ch.street_where(parts)): empty})
    res = _run(row, f, today=date(2026, 1, 3))
    assert res.verdict == "unconfirmed"
    assert res.evidence["comps"][0]["reason"] == "not_found_no_zip"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("923 5th ave"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Henderson", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("923 5th ave")
    newest = date.fromisoformat(_run(r).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + ch.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + ch.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name in ("923 5th ave", "204 oak grove", "500 imaginary"):
        res = _run(_row(name), today=_NEAR[name])
        assert set(res.evidence) <= set(ch._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(ch._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_refuted_comp_set_removes_no_scorer_signal():
    res = _run(_row("500 imaginary"), today=_NEAR["500 imaginary"])
    rec = {**res.to_dict(), "governs": list(ch.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, ch.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "refuted"}
