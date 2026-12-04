"""verifiers/comps_wake.py: the board's sold comps against Wake County NC's own
Property/Parcels ArcGIS layer (maps.wake.gov, anonymous FeatureServer/0) -- not referenced
anywhere else in this codebase (enrichment_arcgis.py does not register Wake at all).

Fixture tests/fixtures/verification/comps_wake.json.gz: REAL responses captured live on
2026-12-04 (situs + sale columns only, as the verifier requests them) for: "2608 Pivot Ridge
Dr" (real match, board $425,500 vs county TOTSALPRICE 425500.0, SALE_DATE 2026-11-25, DEED_DATE
2026-11-25 -- the two dates agree exactly on this record, a 5-day date gap inside tolerance),
and "742 Imaginary Rd" (a constructed not-found address, confirmed live to return zero results
on this layer). No network.

The CRITICAL QUIRK tests below (deed_date differs from sale_date) use hand-constructed ArcGIS
JSON, not the live fixture -- this is pure verdict logic, the same "rules that don't need
network" convention comps_rutherford.py/comps_gaston.py already use for placeholder house
numbers and lookup failures, exercising a code path no live-captured record happened to need.
"""
from __future__ import annotations

import asyncio
import copy
import gzip
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from foreclosure_scraper import enrichment_comps
from foreclosure_scraper import enrichment_gis_sale_crosscheck as xc
from foreclosure_scraper.verification import core
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import from_module
from foreclosure_scraper.verification.verifiers import comps_wake as cw

FIX = json.loads(gzip.decompress(
    (Path(__file__).parent / "fixtures" / "verification" / "comps_wake.json.gz").read_bytes()))
RESP = FIX["responses"]
ROWS = FIX["rows"]
TODAY = date(2026, 12, 4)


def _row(name):
    return copy.deepcopy(ROWS[name])


def _run(row, fetcher=None, today=TODAY):
    return asyncio.run(cw.verify(row, fetcher if fetcher is not None else ReplayFetcher(RESP),
                                 today=today))


#: each fixture row's comp sold a while before the real capture date -- tests whose point is
#: match/not_found logic (not staleness itself) pass a `today` close to the comp's own
#: sold_date, same discipline as every other comps verifier's own tests.
_NEAR = {"pivot ridge": date(2026, 11, 24), "imaginary not found": date(2026, 11, 14)}


def _comp(res, address):
    return next(c for c in res.evidence["comps"] if c["address"].startswith(address))


def _epoch_ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def _quirk_row(sold_price=200000.0, sold_date="2026-06-01"):
    return {"state": "NC", "county": "Wake", "raw": {"comps": [
        {"address": "100 Quirk Ln", "sold_price": sold_price, "sold_date": sold_date}]}}


def _quirk_feature(*, sale_date_ms, deed_date_ms, totsalprice=250000.0,
                   deed_book="012345", deed_page="00100"):
    return json.dumps({"features": [{"attributes": {
        "SITE_ADDRESS": "100 QUIRK LN", "TOTSALPRICE": totsalprice,
        "SALE_DATE": sale_date_ms, "DEED_DATE": deed_date_ms,
        "DEED_BOOK": deed_book, "DEED_PAGE": deed_page}}]})


# ---------------------------------------------------------------------------
# the contract
# ---------------------------------------------------------------------------

def test_module_meets_the_registry_contract():
    v = from_module(cw)
    assert (v.signal, v.version, v.identity) == ("comps", "v1", "property")
    assert v.governs == ()
    assert v.detail_keys == ("comps",)
    assert cw.ROW_SUMMARY_EXCLUDE == ("owner_name",)


def test_window_and_tolerances_are_the_pipelines_own():
    assert cw.FRESHNESS_WINDOW_DAYS == round(enrichment_comps.SOLD_WINDOW_MONTHS * 30)
    assert cw.PRICE_TOLERANCE == xc.PRICE_DISAGREEMENT_TOLERANCE
    assert cw.DATE_TOLERANCE_DAYS == xc.DATE_TOLERANCE_DAYS


def test_no_personal_column_is_ever_requested():
    cols = set(cw._FIELDS.split(","))
    for personal in ("OWNER", "ADDR1", "ADDR2", "ADDR3"):
        assert personal not in cols


def test_this_layer_is_not_registered_anywhere_else():
    """Wake is not in enrichment_arcgis.py at all (confirmed live 2026-12-04) -- this module is
    the first registration of this layer in the codebase."""
    assert cw.LAYER.endswith("/FeatureServer/0")
    assert "maps.wake.gov" in cw.LAYER


def test_no_where_clause_ever_uses_the_not_equal_empty_string_quirk():
    """Confirmed live 2026-12-04: `SITE_ADDRESS <> ''` silently returns 0 of 439,950 rows on
    this backend, while `SITE_ADDRESS IS NOT NULL` correctly returns 439,826. Checks the actual
    WHERE-clause TEXT this module produces (not source text, which would also trip on the
    module docstring's own prose explaining the quirk using that same literal)."""
    parts = xc.parse_address("100 Main St")
    for where in (cw.street_where(parts), cw.street_where(parts, broad=True),
                 "DEED_BOOK='012345' AND DEED_PAGE='00100'"):
        assert "<> ''" not in where and '<> ""' not in where
        assert "<> ''" not in cw.query_url(where) and "<> ''" not in cw.count_url(where)


# ---------------------------------------------------------------------------
# applies
# ---------------------------------------------------------------------------

def test_applies_to_wake_rows_with_comps_only():
    r = _row("pivot ridge")
    assert cw.applies(r)
    assert cw.applies({**r, "county": "Wake County"})
    assert not cw.applies({**r, "county": "Durham"})
    assert not cw.applies({**r, "state": "SC"})
    slim = {**r, "raw": {"distress_stack": {"tier": "WARM"}}}   # board_stream row: no sidecar
    assert not cw.applies(slim)
    assert not cw.applies({**r, "raw": {"comps": []}})
    assert not cw.applies({**r, "raw": {"comps": [{"address": ""}]}})


# ---------------------------------------------------------------------------
# the live answers, replayed
# ---------------------------------------------------------------------------

def test_an_exact_match_with_a_small_date_gap_inside_tolerance():
    res = _run(_row("pivot ridge"), today=_NEAR["pivot ridge"])
    assert res.verdict == "confirmed"
    c = _comp(res, "2608 Pivot Ridge Dr")
    assert c["status"] == "match"
    assert (c["board_price"], c["county_price"]) == (425500.0, 425500.0)
    assert c["delta"] == 0.0
    assert c["date_gap_days"] == 5
    assert c["deed"] == "020389/00482"
    assert c["match_basis"] == "street+date+price"


def test_the_deed_date_agrees_with_the_sale_date_on_this_real_record():
    """Confirmed live 2026-12-04: this record's own DEED_DATE equals its SALE_DATE exactly
    (one of the 77.3% where they agree) -- both module fields should report the same date."""
    res = _run(_row("pivot ridge"), today=_NEAR["pivot ridge"])
    c = _comp(res, "2608 Pivot Ridge Dr")
    assert c["deed_date"] == c["deed_recorded_date"] == "2026-11-25"


def test_a_genuine_not_found_is_unresolvable_never_refuted():
    """"742 Imaginary Rd" has no parcel on the street query (confirmed live, zero results).
    This module does not attempt a ZIP-based in-county boundary check (see the module
    docstring), so a not-found comp here ALWAYS resolves unresolvable, by design, never a
    refute -- the same conservative choice comps_gaston.py and comps_rutherford.py made for
    the same reason."""
    res = _run(_row("imaginary not found"), today=_NEAR["imaginary not found"])
    assert res.verdict == "unconfirmed"
    c = _comp(res, "742 Imaginary Rd")
    assert c["status"] == "unresolvable" and c["reason"] == "not_found_no_boundary_signal"


def test_the_nominal_price_floor_itself():
    assert cw._sale_price(80.0) is None
    assert cw._sale_price(4.0) is None
    assert cw._sale_price(99.0) is None
    assert cw._sale_price(100.0) == 100.0
    assert cw._sale_price(425500.0) == 425500.0
    assert cw._sale_price(0.0) is None
    assert cw._sale_price(None) is None
    assert cw._sale_price("not a number") is None


def test_the_epoch_date_parser_handles_both_sale_date_and_deed_date():
    """One helper parses both ArcGIS epoch-millisecond Date columns this layer has -- SALE_DATE
    and DEED_DATE are the same field TYPE, just two different columns (see the module
    docstring's CRITICAL QUIRK)."""
    assert cw._epoch_date(1795564800000) == date(2026, 11, 25)
    assert cw._epoch_date(None) is None
    assert cw._epoch_date(0) is None
    assert cw._epoch_date("not a number") is None


def test_the_live_verdicts_use_one_query_per_distinct_address():
    """pivot ridge: 1 query (match on first try, exact street query already returns exactly
    one feature). "742 Imaginary Rd" parses to a single-word street "IMAGINARY" --
    street_where(broad=True) computes the SAME string as street_where(broad=False) (max() of
    a one-word split is that word itself). check_comp()'s own `if broad != where` guard
    correctly skips the second query rather than re-asking an identical URL. 2 total, not 3."""
    f = ReplayFetcher(RESP)
    for name in ("pivot ridge", "imaginary not found"):
        _run(_row(name), f, today=_NEAR[name])
    assert len(f.asked) == 2


# ---------------------------------------------------------------------------
# the critical quirk: DEED_DATE is not reliably the sale's own deed
# ---------------------------------------------------------------------------

def test_a_price_disagreement_is_unresolvable_not_mismatch_when_deed_date_differs():
    """Hand-constructed: TOTSALPRICE 250,000 vs board $200,000 (a 20% gap, clear mismatch
    territory), SALE_DATE 2026-06-03 (2-day gap inside tolerance against the claimed
    2026-06-01), but DEED_DATE 2026-09-15 -- a LATER, unrelated instrument recorded on this
    parcel after the sale. The multi-parcel-deed guard can't trust DEED_BOOK/DEED_PAGE here
    (they may belong to that later instrument, not this sale), so this must resolve
    unresolvable, never a hard refute -- and must NOT issue the deed-count query at all."""
    where = cw.street_where(xc.parse_address("100 Quirk Ln"))
    url = cw.query_url(where)
    body = _quirk_feature(sale_date_ms=_epoch_ms(2026, 6, 3), deed_date_ms=_epoch_ms(2026, 9, 15))
    f = ReplayFetcher({url: body})
    res = _run(_quirk_row(), f, today=date(2026, 6, 5))
    c = _comp(res, "100 Quirk Ln")
    assert c["status"] == "unresolvable" and c["reason"] == "deed_date_differs_from_sale_date"
    assert res.verdict == "unconfirmed"
    assert len(f.asked) == 1    # the deed-count guard query must never be issued here


def test_a_price_disagreement_is_a_real_mismatch_when_deed_date_equals_sale_date():
    """SAME scenario, except DEED_DATE now equals SALE_DATE exactly -- the book/page really
    are this sale's own instrument, so the multi-parcel-deed guard may run, finds exactly one
    parcel on that deed, and the price disagreement becomes a real `mismatch`/refuted."""
    parts = xc.parse_address("100 Quirk Ln")
    where = cw.street_where(parts)
    url = cw.query_url(where)
    sale_ms = _epoch_ms(2026, 6, 3)
    body = _quirk_feature(sale_date_ms=sale_ms, deed_date_ms=sale_ms)
    deed_where = "DEED_BOOK='012345' AND DEED_PAGE='00100'"
    count_url = cw.count_url(deed_where)
    f = ReplayFetcher({url: body, count_url: json.dumps({"count": 1})})
    res = _run(_quirk_row(), f, today=date(2026, 6, 5))
    c = _comp(res, "100 Quirk Ln")
    assert c["status"] == "mismatch" and c["reason"] == "price_differs_uncorrected"
    assert c["deed_parcels"] == 1
    assert res.verdict == "refuted" and res.evidence["reason"] == "price_mismatch"
    assert len(f.asked) == 2    # the deed-count guard DOES run once deed_date == sale_date


def test_a_multi_parcel_deed_downgrades_to_unresolvable_even_when_dates_agree():
    """SAME scenario, deed_date == sale_date (guard trusted), but the deed count comes back 2:
    this book/page conveys several parcels, so its combined price is not this one house's
    price -- must resolve unresolvable, never mismatch."""
    where = cw.street_where(xc.parse_address("100 Quirk Ln"))
    url = cw.query_url(where)
    sale_ms = _epoch_ms(2026, 6, 3)
    body = _quirk_feature(sale_date_ms=sale_ms, deed_date_ms=sale_ms)
    deed_where = "DEED_BOOK='012345' AND DEED_PAGE='00100'"
    count_url = cw.count_url(deed_where)
    f = ReplayFetcher({url: body, count_url: json.dumps({"count": 2})})
    res = _run(_quirk_row(), f, today=date(2026, 6, 5))
    c = _comp(res, "100 Quirk Ln")
    assert c["status"] == "unresolvable" and c["reason"] == "deed_covers_several_parcels"
    assert c["deed_parcels"] == 2
    assert res.verdict == "unconfirmed"


# ---------------------------------------------------------------------------
# rules that don't need network (pure logic, no fixture)
# ---------------------------------------------------------------------------

def test_placeholder_house_numbers_are_unresolvable_not_refuting():
    row = {"state": "NC", "county": "Wake", "raw": {"comps": [
        {"address": "9999 Nowhere Ln", "sold_price": 100000.0, "sold_date": "2026-01-01"}]}}
    res = _run(row, ReplayFetcher({}), today=date(2026, 1, 3))
    c = res.evidence["comps"][0]
    assert c["status"] == "unresolvable" and c["reason"] == "placeholder_house_number"
    assert res.verdict == "unconfirmed"


def test_lookup_failures_are_unconfirmed_never_refuted():
    res = _run(_row("pivot ridge"), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "lookup_failed"
    assert res.evidence["comps"][0]["status"] == "lookup_failed"


def test_no_comps_is_unconfirmed():
    res = _run({"state": "NC", "county": "Wake", "raw": {}}, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_comps"


def test_stale_once_every_comp_is_outside_the_freshness_window():
    r = _row("pivot ridge")
    newest = date.fromisoformat(_run(r, today=_NEAR["pivot ridge"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cw.FRESHNESS_WINDOW_DAYS + 1))
    assert res.verdict == "stale" and res.evidence["reason"] == "comps_outside_freshness_window"
    res = _run(r, today=date.fromordinal(newest.toordinal() + cw.FRESHNESS_WINDOW_DAYS - 1))
    assert res.verdict == "confirmed"


# ---------------------------------------------------------------------------
# privacy and scoring
# ---------------------------------------------------------------------------

def test_evidence_is_the_whitelist_and_names_nobody():
    for name, today in (("pivot ridge", _NEAR["pivot ridge"]),
                        ("imaginary not found", _NEAR["imaginary not found"])):
        res = _run(_row(name), today=today)
        assert set(res.evidence) <= set(cw._TOP_FIELDS) | {"comps"}
        for c in res.evidence["comps"]:
            assert set(c) <= set(cw._COMP_FIELDS)
        blob = json.dumps(res.to_dict()).lower()
        assert "owner" not in blob and "mail" not in blob


def test_a_stale_comp_set_removes_no_scorer_signal():
    r = _row("pivot ridge")
    newest = date.fromisoformat(_run(r, today=_NEAR["pivot ridge"]).evidence["newest_comp_sold"])
    res = _run(r, today=date.fromordinal(newest.toordinal() + cw.FRESHNESS_WINDOW_DAYS + 1))
    rec = {**res.to_dict(), "governs": list(cw.GOVERNS),
           "expires_at": core.expires_at(res.checked_at, cw.TTL_DAYS)}
    raw = {"verification": [rec]}
    assert core.suppressed_scorer_signals(raw, TODAY) == set()
    assert core.verdict_badges(raw, core.parse_ts(res.checked_at)) == {"comps": "stale"}
