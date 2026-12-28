"""Lead-signals enricher — list-stacking (signal_stack) + intent score.

Pure computation over already-collected signals, so these tests seed raw the
way the upstream enrichers (distress_score, grade, tax_owed, etc.) leave it.
"""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper.enrichment_lead_signals import (
    _band,
    _facet_signals,
    _intent_score,
    _signal_stack,
    enrich_lead_signals,
)
from foreclosure_scraper.models import Listing, ListingType, PropertyKind


def _li(*, raw: dict | None = None, source: str = "test",
        listing_type: ListingType = ListingType.FORECLOSURE_SALE, **kw) -> Listing:
    base = dict(
        source=source,
        source_url="https://example.com/x",
        listing_type=listing_type,
        property_kind=PropertyKind.SINGLE_FAMILY,
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
        raw=raw if raw is not None else {},
    )
    base.update(kw)
    return Listing(**base)


# ---- _facet_signals: cross-cutting distress folded in from other raw keys ----

# CHANGED 2026-09-21 (audit F13): facet names are the scorer's own signal names, so one fact
# reads once. A real tax balance is `recorded_debt` (it used to read `tax_delinquent` AND
# `recorded_debt` AND the listing's own `tax_lien`), an open code case or a condemnation is
# `code_enforcement`, a confirmed vacant structure is `vacant_structure`.
def test_facet_tax_balance_is_recorded_debt():
    li = _li(raw={"tax_owed": {"balance": 4200}})
    assert "recorded_debt" in _facet_signals(li)
    assert "tax_delinquent" not in _facet_signals(li)


def test_facet_tax_balance_ignores_zero_balance():
    li = _li(raw={"tax_owed": {"balance": 0}})
    assert "recorded_debt" not in _facet_signals(li)


def test_facet_code_enforcement_condemned_vacant():
    li = _li(raw={"code_enforcement": True, "condemned": True,
                  "vacancy": {"vacant": True, "boarded_up": False}})
    f = _facet_signals(li)
    assert {"code_enforcement", "vacant_structure"} <= f
    assert not ({"condemned", "vacant"} & f)          # synonyms are gone


def test_facet_liens_and_recorded_debt():
    # an actual judgment counts; an assessed-value placeholder in amount_owed does not (F1)
    li = _li(raw={
        "liens": [{"type": "state_tax", "amount": 900}],
        "amount_owed": {"value": 150000, "source": "judgment", "is_actual_debt": True},
    })
    f = _facet_signals(li)
    assert "lien" in f and "recorded_debt" in f
    est = _li(raw={"amount_owed": {"value": 150000, "source": "assessed_value", "is_actual_debt": False}})
    assert "recorded_debt" not in _facet_signals(est)


def test_facet_absentee_and_out_of_state():
    li = _li(raw={"owner_mailing": {"absentee": True, "out_of_state": True,
                                     "mailing": "1 OTHER RD ELSEWHERE GA 30301", "mail_state": "GA"}}, state="NC")
    f = _facet_signals(li)
    assert {"absentee_owner", "out_of_state_owner"} <= f


def test_facet_storm_damage_from_helene_source():
    li = _li(source="counties_nc.asheville_helene", raw={})
    assert "storm_damage" in _facet_signals(li)


def test_facet_relationship_divorce():
    li = _li(raw={"relationship_signal": {"kind": "divorce"}})
    assert "divorce" in _facet_signals(li)


# 2026-10-02 population-scale validation (n=50/846 Buncombe liensnc rows, 176 RoD
# instruments pulled): 0% were a genuine lien anywhere in the sample -- liensnc is a
# lien-AGENT filing system, not a lien registry (project memory "liensnc re-parse and
# lead class"). distress_score._is_liensnc() already keeps the base listing-type signal
# from scoring a liensnc row (A8); this facet is the second, previously-unguarded path
# that read raw['builder_distress'] directly regardless of source.
def test_facet_builder_distress_discounted_for_liensnc_source():
    li = _li(source="counties_generic.liensnc",
             raw={"builder_distress": {"related_filings": True, "cluster": True}})
    assert "builder_distress" not in _facet_signals(li)


def test_facet_builder_distress_still_counts_off_a_non_liensnc_source():
    """The gate is source-scoped (mirrors _is_liensnc), not a blanket ban on the
    signal name -- a future source with real evidence would still count."""
    li = _li(source="test", raw={"builder_distress": {"cluster": True}})
    assert "builder_distress" in _facet_signals(li)


def test_liensnc_builder_distress_does_not_inflate_signal_stack_or_intent():
    """A liensnc row with NO other distress evidence must not read as a stacked,
    FINANCIAL-category lead purely off the lien-agent cluster flag."""
    li = _li(source="counties_generic.liensnc",
             listing_type=ListingType.DISTRESSED,
             raw={"builder_distress": {"related_filings": True, "cluster": True}})
    ss = _signal_stack(li)
    assert "builder_distress" not in ss["signals"]
    assert ss["count"] == 0
    assert "FINANCIAL" not in ss["categories"]
    assert _intent_score(li) == 0


# ---- _signal_stack: superset of the distress-stack signal list ----

def test_signal_stack_is_superset_of_distress_signals():
    li = _li(raw={
        "distress_stack": {"tier": "WARM", "stack": 1, "score": 30,
                           "signals": ["foreclosure_sale"]},
        "tax_owed": {"balance": 3000},
        "code_enforcement": True,
    })
    ss = _signal_stack(li)
    # base foreclosure signal + 2 folded facets
    assert "foreclosure_sale" in ss["signals"]
    assert "recorded_debt" in ss["signals"]
    assert "code_enforcement" in ss["signals"]
    # CHANGED 2026-09-21 (F13): `count` is the number of distinct CATEGORIES. The foreclosure and
    # the tax balance are both FINANCIAL, so this reads 2, not 3.
    assert ss["count"] == 2
    assert ss["categories"] == ["FINANCIAL", "PROPERTY"]


def test_signal_stack_dedupes_overlap():
    """A facet whose name already appears in the distress signals must not
    double-count (recorded_debt is in both)."""
    li = _li(raw={
        "distress_stack": {"stack": 1, "score": 20, "signals": ["recorded_debt"]},
        "amount_owed": {"value": 99000},
    })
    ss = _signal_stack(li)
    assert ss["signals"].count("recorded_debt") == 1
    assert ss["count"] == 1


def test_signal_stack_empty_when_no_signals():
    ss = _signal_stack(_li(raw={}))
    assert ss == {"count": 0, "signals": [], "categories": []}


# ---- _intent_score: 0-100 normalized ----

def test_intent_zero_with_nothing():
    assert _intent_score(_li(raw={})) == 0


def test_intent_scales_with_stack_score_grade():
    # stack 3 -> 30, score 90 -> 45, grade 100 -> 25  == 100
    li = _li(raw={
        "distress_stack": {"stack": 3, "score": 90, "signals": ["a", "b", "c"]},
        "grade": {"overall": "A", "overall_score": 100},
    })
    assert _intent_score(li) == 100


def test_intent_is_bounded_0_100():
    # Over-max inputs still clamp to 100.
    li = _li(raw={
        "distress_stack": {"stack": 9, "score": 500, "signals": []},
        "grade": {"overall_score": 999},
    })
    assert _intent_score(li) == 100
    # Title-trap negative score never drags intent below the grade/stack floor.
    li2 = _li(raw={
        "distress_stack": {"stack": 1, "score": -20, "signals": ["x"]},
        "grade": {"overall_score": 0},
    })
    assert _intent_score(li2) == 10  # stack 1 -> 10, distress clamped to 0, grade 0


def test_intent_partial_components():
    # stack 2 -> 20, score 45 -> 22.5, grade 60 -> 15  == 57.5 -> 58
    li = _li(raw={
        "distress_stack": {"stack": 2, "score": 45, "signals": ["a", "b"]},
        "grade": {"overall_score": 60},
    })
    assert _intent_score(li) == 58


# ---- _band ----

def test_band_thresholds():
    assert _band(75) == "hot"
    assert _band(70) == "hot"
    assert _band(69) == "warm"
    assert _band(45) == "warm"
    assert _band(44) == "cool"
    assert _band(20) == "cool"
    assert _band(19) == "cold"
    assert _band(0) == "cold"


# ---- enrich_lead_signals: end to end ----

def test_enrich_attaches_fields_and_stats():
    hot = _li(raw={
        "distress_stack": {"tier": "HOT", "stack": 3, "score": 88,
                           "signals": ["foreclosure_sale", "probate", "code_enforcement"]},
        "grade": {"overall": "A", "overall_score": 92},
        "tax_owed": {"balance": 5000},
    })
    cold = _li(raw={"distress_stack": {"stack": 0, "score": 0, "signals": []},
                    "grade": {"overall_score": 10}})
    stats = enrich_lead_signals([hot, cold])

    assert hot.raw["signal_stack"]["count"] >= 3
    assert "recorded_debt" in hot.raw["signal_stack"]["signals"]      # F13: was tax_delinquent
    assert hot.raw["intent_score"] >= 70
    assert hot.raw["intent_band"] == "hot"

    assert cold.raw["intent_score"] < 20
    assert cold.raw["intent_band"] == "cold"

    assert stats["scored"] == 2
    assert stats["with_multi_stack"] >= 1
    assert stats["hot"] >= 1
    assert stats["max_stack"] >= 3


def test_sold_confirmed_zeroed():
    li = _li(raw={
        "sold_confirmed": True,
        "distress_stack": {"stack": 3, "score": 88, "signals": ["a", "b", "c"]},
        "grade": {"overall_score": 95},
        # a stale score from a prior run must be overwritten, not kept:
        "intent_score": 99, "signal_stack": {"count": 3, "signals": ["a", "b", "c"]},
    })
    stats = enrich_lead_signals([li])
    assert li.raw["intent_score"] == 0
    assert li.raw["signal_stack"] == {"count": 0, "signals": []}
    assert li.raw["intent_band"] == "cold"
    assert stats["scored"] == 0  # sold leads are not counted as scored


def test_idempotent():
    li = _li(raw={
        "distress_stack": {"stack": 2, "score": 40, "signals": ["foreclosure_sale", "tax_sale"]},
        "grade": {"overall_score": 70},
    })
    enrich_lead_signals([li])
    first = dict(li.raw["signal_stack"]), li.raw["intent_score"]
    enrich_lead_signals([li])
    second = dict(li.raw["signal_stack"]), li.raw["intent_score"]
    assert first == second


def test_gate_disables(monkeypatch):
    import foreclosure_scraper.enrichment_lead_signals as mod
    monkeypatch.setattr(mod, "_ENABLED", False)
    li = _li(raw={"distress_stack": {"stack": 3, "score": 88, "signals": ["a", "b", "c"]}})
    stats = mod.enrich_lead_signals([li])
    assert stats["scored"] == 0
    assert "signal_stack" not in li.raw  # untouched when gated off
