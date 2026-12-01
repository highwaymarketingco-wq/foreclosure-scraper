"""verifiers/comps_lincoln.py: the board's sold comps against Lincoln County NC's own
arcgisserver.lincolncountync.gov parcel layer (Server_TaxParcelViewerSP/MapServer/0, the same
layer already registered and audited in enrichment_arcgis.py).

Fixture tests/fixtures/verification/comps_lincoln.json.gz: REAL responses captured live on
2026-12-01 (situs + sale columns only, as the verifier requests them) for: "156 Shields Dr"
(real match, board $399,000 vs county SALEPRICE 399000, SDATE "07/14/2026" -- a 1-day gap
inside tolerance), "2720 Startown Rd" (real exact match, both price and date identical), "401
Little St" (a REAL later deed: county SALEPRICE 0/nominal-floor, SDATE "08/20/2026" -- 112 days
after the board's claimed 2026-04-30 sale, beyond DATE_TOLERANCE_DAYS, exercising the
later-sale-on-record guard with real data rather than a synthetic case), and "999 Nowhere Ln"
(a genuine not-found: zero results on the exact query, which also equals the broad query since
"NOWHERE" is already a single word). No network.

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
    assert c["match_basis"] == "street+date+price"


def test_an_exact_match_on_both_fields():
    res = _run(_row("startown"), today=_NEAR["startown"])
    assert res.verdict == "confirmed"
    c = _comp(res, "2720 Startown Rd")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (93000.0, 93000.0)
    assert c["date_gap_days"] == 0
    assert c["deed"] == "3501/464"


def test_a_later_deed_on_the_same_address_is_unresolvable_never_mismatch():
    """"401 Little St" has a REAL later deed on record (county SALEPRICE 0 -- below
    NOMINAL_PRICE_FLOOR -- SDATE 08/20/2026, 112 days after the board's claimed 2026-04-30
    sale). Without the date-gap guard this would wrongly compare a $145,000 claimed price
    against a $0/nominal current record and refute a comp that may simply predate this
    layer's latest deed -- the SAME "only the latest deed" limitation every comps verifier
    in this vein already guards against, confirmed here with REAL data, not a synthetic case."""
    res = _run(_row("little later-sale"), today=_NEAR["little later-sale"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "401 Little St")
    assert c["status"] == "unresolvable" and c["reason"] == "later_sale_on_record"
    assert c["date_gap_days"] == 112
    assert c.get("county_price") is None   # never reached: date gap short-circuits first


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"999 Nowhere Ln" has no parcel on either the exact or broad street query. This module
    does not attempt a ZIP-based in-county boundary check (see the module docstring), so a
    not-found comp here ALWAYS resolves unresolvable, by design, never a refute."""
    res = _run(_row("nowhere not found"), today=_NEAR["nowhere not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "999 Nowhere Ln")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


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


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """Each of the 4 fixture addresses parses to a single-word street (SHIELDS, STARTOWN,
    LITTLE, NOWHERE), so street_where(broad=True) always computes the SAME string as
    street_where(broad=False) -- check_comp()'s own `if broad != where` guard correctly
    skips the redundant second query. 4 total, not 8."""
    f = ReplayFetcher(RESP)
    for name in ("shields", "startown", "little later-sale", "nowhere not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 4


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
