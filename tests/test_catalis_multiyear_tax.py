"""enrichment_catalis_multiyear_tax: pure, no-network restatement of
raw['catalis_roll'] (sc_catalis_delinquent_roll.py's own already-aggregated per-parcel shape,
aggregate_bills()) into the two shared contract keys raw['multi_year_delinquent_tax'] /
raw['two_year_delinquent']. Fixtures below use the exact dict shape aggregate_bills() produces
(years/years_delinquent/unpaid_bill_years/oldest_year/is_two_year_plus/total_due/bills/county),
not a simplified stand-in.
"""
from __future__ import annotations

from datetime import date

from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from foreclosure_scraper.enrichment_catalis_multiyear_tax import (
    build_multiyear_block, build_two_year_block, enrich_catalis_multiyear_tax, late_years,
)

#: Fixed "today" for every test: SC's delinquent date is Jan 16 of the year after the levy
#: year (tax_calendar / sc_catalis_delinquent_roll.py's own docstring), so on this date 2023/2024
#: are matured, 2025 is on the edge (its own Jan 16 2026 has already passed too, so 2025 is ALSO
#: matured), and 2026 (the current levy) is not late yet (its own delinquent date is Jan 16 2027).
TODAY = date(2026, 12, 1)


def _cr(county="Aiken", total_due=100.0, years=None, bills=None, unpaid_bill_years=None,
       oldest_year=None, years_delinquent=None, is_two_year_plus=None, no_years_key=False) -> dict:
    """The real raw['catalis_roll'] shape aggregate_bills() writes. `years` defaults to a single
    already-matured year; pass no_years_key=True for Pickens' own per-bill shape (no 'years' list
    at all -- aggregate_by_parcel=False, see sc_catalis_delinquent_roll.RULE_DEFAULT)."""
    if no_years_key:
        return {"county": county, "parcel_number": "123-45-67-890", "total_due": total_due,
                "year": 2025, "owner": "SOME OWNER"}
    years = years if years is not None else [2025]
    bills = bills if bills is not None else [
        {"year": y, "billing_id": f"B{y}", "total_due": total_due / len(years)} for y in years]
    return {
        "county": county,
        "parcel_number": "123-45-67-890",
        "owner": "SOME OWNER",
        "years": years,
        "bills": bills,
        "total_due": total_due,
        "unpaid_bill_years": unpaid_bill_years if unpaid_bill_years is not None else len(years),
        "oldest_year": oldest_year if oldest_year is not None else (years[0] if years else None),
        "years_delinquent": years_delinquent if years_delinquent is not None else len(years),
        "is_two_year_plus": is_two_year_plus if is_two_year_plus is not None else len(years) >= 2,
    }


def _li(parcel="123-45-67-890", county="Aiken", state="SC", raw=None) -> Listing:
    return Listing(source="counties_sc.sc_catalis_delinquent_roll", source_url="https://x/1",
                  listing_type=ListingType.TAX_LIEN, property_kind=PropertyKind.UNKNOWN,
                  county=county, state=state, parcel_id=parcel, raw=raw or {})


# ---------------------------------------------------------------------------
# late_years
# ---------------------------------------------------------------------------

def test_late_years_excludes_the_not_yet_late_current_levy():
    cr = _cr(years=[2023, 2024, 2026])
    late = late_years(cr, "SC", "Aiken", TODAY)
    assert late == [2023, 2024]  # 2026 hasn't crossed its own Jan 16 2027 delinquent date yet


def test_late_years_empty_when_no_years_list_at_all():
    cr = _cr(no_years_key=True)
    assert late_years(cr, "SC", "Aiken", TODAY) == []


def test_late_years_empty_list_input_is_empty_output():
    assert late_years(_cr(years=[]), "SC", "Aiken", TODAY) == []


# ---------------------------------------------------------------------------
# build_two_year_block
# ---------------------------------------------------------------------------

def test_two_year_block_single_late_year_not_two_plus():
    cr = _cr(years=[2025])
    blk = build_two_year_block(cr, late_years(cr, "SC", "Aiken", TODAY))
    assert blk == {"is_two_year_plus": False, "years": 1, "oldest_year": 2025,
                   "source": "counties_sc.sc_catalis_delinquent_roll"}


def test_two_year_block_multi_year_is_two_plus():
    cr = _cr(years=[2023, 2024, 2025])
    blk = build_two_year_block(cr, late_years(cr, "SC", "Aiken", TODAY))
    assert blk["is_two_year_plus"] is True
    assert blk["years"] == 3
    assert blk["oldest_year"] == 2023


def test_two_year_block_zero_late_years_still_written_unconditionally():
    # Matches sc_catalis_delinquent_roll.py's own aggregate_bills(): two_year_delinquent is
    # written for every row, even one whose only unpaid bill is the current, not-yet-late levy.
    cr = _cr(years=[2026])
    blk = build_two_year_block(cr, late_years(cr, "SC", "Aiken", TODAY))
    assert blk["is_two_year_plus"] is False
    assert blk["years"] == 0


# ---------------------------------------------------------------------------
# build_multiyear_block
# ---------------------------------------------------------------------------

def test_multiyear_block_single_year_fails_gate():
    cr = _cr(years=[2025])
    assert build_multiyear_block(cr, late_years(cr, "SC", "Aiken", TODAY)) is None


def test_multiyear_block_not_yet_late_current_year_does_not_count_toward_the_gate():
    # 2024 is the only matured year; 2026 is the current levy, not late yet -- 1 late year,
    # not 2, must fail the gate even though the row's own `years` list has 2 entries.
    cr = _cr(years=[2024, 2026])
    assert build_multiyear_block(cr, late_years(cr, "SC", "Aiken", TODAY)) is None


def test_multiyear_block_qualifies_consecutive():
    cr = _cr(county="Aiken", total_due=2910.57, years=[2023, 2024, 2025])
    late = late_years(cr, "SC", "Aiken", TODAY)
    blk = build_multiyear_block(cr, late, "123-45-67-890")
    assert blk is not None
    assert blk["years"] == [2023, 2024, 2025]
    assert blk["years_delinquent"] == 3
    assert blk["consecutive_years"] == 3
    assert blk["total_due"] == 2910.57
    assert blk["total_owed"] == 2910.57
    assert blk["amount_basis"] == "aggregate_across_years"
    assert blk["source"] == "counties_sc.sc_catalis_delinquent_roll"
    assert blk["county"] == "Aiken"
    assert blk["first_year"] == 2023
    assert blk["latest_year"] == 2025
    assert blk["bills"] == cr["bills"]
    assert blk["parcel_key"] == "1234567890"  # _normalize_parcel("123-45-67-890")
    assert "per_year" not in blk  # honestly scoped: no per-year split invented


def test_multiyear_block_nonconsecutive_run_length():
    cr = _cr(years=[2021, 2022, 2023, 2026])  # 2026 not late yet; the matured run is 2021-2023
    late = late_years(cr, "SC", "Aiken", TODAY)
    blk = build_multiyear_block(cr, late, "123-45-67-890")
    assert blk["years"] == [2021, 2022, 2023]
    assert blk["consecutive_years"] == 3


def test_multiyear_block_without_parcel_id_has_no_parcel_key():
    cr = _cr(years=[2023, 2024])
    blk = build_multiyear_block(cr, late_years(cr, "SC", "Aiken", TODAY), parcel_id=None)
    assert "parcel_key" not in blk


def test_multiyear_block_pickens_shape_no_years_list_is_safe_noop():
    # Pickens: aggregate_by_parcel=False, no 'years' list at all on its own catalis_roll block.
    cr = _cr(county="Pickens", no_years_key=True)
    assert late_years(cr, "SC", "Pickens", TODAY) == []
    assert build_multiyear_block(cr, [], "999-99-99-999") is None


# ---------------------------------------------------------------------------
# enrich_catalis_multiyear_tax: walks Listing objects
# ---------------------------------------------------------------------------

def test_enrich_skips_rows_without_the_source_block():
    li = _li(raw={})
    stats = enrich_catalis_multiyear_tax([li], today=TODAY)
    assert stats["eligible"] == 0
    assert "multi_year_delinquent_tax" not in li.raw
    assert "two_year_delinquent" not in li.raw


def test_enrich_skips_pickens_shape_rows_with_no_years_list():
    li = _li(county="Pickens", raw={"catalis_roll": _cr(county="Pickens", no_years_key=True)})
    stats = enrich_catalis_multiyear_tax([li], today=TODAY)
    assert stats["eligible"] == 0
    assert stats["no_years_list"] == 1
    assert "multi_year_delinquent_tax" not in li.raw
    assert "two_year_delinquent" not in li.raw


def test_enrich_writes_two_year_for_every_row_but_multiyear_only_when_qualified():
    li1 = _li(raw={"catalis_roll": _cr(years=[2025])})
    li2 = _li(parcel="999-88-77-666",
              raw={"catalis_roll": _cr(total_due=4351.37, years=[2023, 2024, 2025])})
    stats = enrich_catalis_multiyear_tax([li1, li2], today=TODAY)
    assert stats["eligible"] == 2
    assert stats["two_year_written"] == 2
    assert stats["multiyear_qualified"] == 1
    assert stats["multiyear_insufficient_years"] == 1
    assert "multi_year_delinquent_tax" not in li1.raw
    assert li1.raw["two_year_delinquent"]["is_two_year_plus"] is False
    assert li2.raw["multi_year_delinquent_tax"]["years"] == [2023, 2024, 2025]
    assert li2.raw["two_year_delinquent"]["is_two_year_plus"] is True
    # parcel_key comes from the ROW's own parcel_id (Catalis always sets this from the API's own
    # ParcelNumber) -- not optional, see module docstring / test_enrich_block_binds_to_its_own_row.
    assert li2.raw["multi_year_delinquent_tax"]["parcel_key"] == "9998877666"


def test_enrich_does_not_overwrite_existing_blocks():
    sentinel_mydt = {"years": [1999], "manual": True}
    sentinel_tyd = {"is_two_year_plus": True, "manual": True}
    li = _li(raw={
        "catalis_roll": _cr(years=[2023, 2024]),
        "multi_year_delinquent_tax": sentinel_mydt,
        "two_year_delinquent": sentinel_tyd,
    })
    stats = enrich_catalis_multiyear_tax([li], today=TODAY)
    assert stats["eligible"] == 0
    assert li.raw["multi_year_delinquent_tax"] is sentinel_mydt
    assert li.raw["two_year_delinquent"] is sentinel_tyd


def test_enrich_fills_missing_mydt_without_disturbing_a_scraper_written_two_year_block():
    # The common real-board case: sc_catalis_delinquent_roll.py's own aggregate_bills() already
    # wrote two_year_delinquent directly; only multi_year_delinquent_tax is actually missing.
    scraper_tyd = {"is_two_year_plus": True, "years": 3, "oldest_year": 2023,
                   "source": "counties_sc.sc_catalis_delinquent_roll"}
    li = _li(raw={"catalis_roll": _cr(years=[2023, 2024, 2025]),
                 "two_year_delinquent": scraper_tyd})
    stats = enrich_catalis_multiyear_tax([li], today=TODAY)
    assert stats["eligible"] == 1
    assert stats["two_year_written"] == 0  # left untouched, already a dict
    assert stats["multiyear_qualified"] == 1
    assert li.raw["two_year_delinquent"] is scraper_tyd
    assert li.raw["multi_year_delinquent_tax"]["years"] == [2023, 2024, 2025]


def test_enrich_respects_the_min_years_env_var(monkeypatch):
    monkeypatch.setenv("CATALIS_MYDT_MIN_YEARS", "3")
    import importlib
    import foreclosure_scraper.enrichment_catalis_multiyear_tax as mod
    importlib.reload(mod)
    try:
        li = _li(raw={"catalis_roll": _cr(years=[2023, 2024])})  # 2 late years, now insufficient
        stats = mod.enrich_catalis_multiyear_tax([li], today=TODAY)
        assert stats["multiyear_insufficient_years"] == 1
        assert "multi_year_delinquent_tax" not in li.raw
    finally:
        monkeypatch.delenv("CATALIS_MYDT_MIN_YEARS", raising=False)
        importlib.reload(mod)


# ---------------------------------------------------------------------------
# tax_binding.bind_block(): the block MUST survive the real scrub, not just this module's own
# logic. A raw['multi_year_delinquent_tax'] block has no entry of its own in tax_binding.
# _BLOCK_SOURCE_TAILS (only a vendor-named block like 'catalis_roll' does), so without
# parcel_key -- the one thing BLOCK_PARCEL_FIELDS checks for this key -- bind_block() falls all
# the way through to "no_evidence" and scrub_unbound_tax() deletes it on the very next
# enrich_tax_owed() pass (module docstring). This imports the REAL tax_binding module, not a
# stand-in, so a change to either file that reopens this hole fails a test instead of silently
# shipping a bridge that writes data enrich_tax_owed() immediately erases.
# ---------------------------------------------------------------------------

def test_enrich_block_survives_tax_binding_scrub():
    from foreclosure_scraper import tax_binding as tb

    li = _li(parcel="123-45-67-890",
             raw={"catalis_roll": _cr(years=[2023, 2024, 2025])})
    enrich_catalis_multiyear_tax([li], today=TODAY)
    mydt = li.raw["multi_year_delinquent_tax"]
    assert "parcel_key" in mydt
    verdict = tb.bind_block(li, "multi_year_delinquent_tax", mydt)
    assert verdict in tb.BOUND, f"would be scrubbed: verdict={verdict!r}"

    unbound = tb.scrub_unbound_tax([li])
    assert "multi_year_delinquent_tax" in li.raw  # survived the real scrub pass
    assert not unbound or unbound.get("rows_scrubbed") in (0, None)


def test_without_parcel_key_the_block_would_be_scrubbed():
    """Negative control: proves the test above is actually exercising the real risk, not a
    tautology. A hand-built block with no parcel_key (what this module wrote before the fix)
    is 'no_evidence' and does not survive."""
    from foreclosure_scraper import tax_binding as tb

    li = _li(parcel="123-45-67-890", raw={
        "catalis_roll": _cr(years=[2023, 2024, 2025]),
        "multi_year_delinquent_tax": {"years": [2023, 2024, 2025], "years_delinquent": 3,
                                      "total_due": 500.0,
                                      "source": "counties_sc.sc_catalis_delinquent_roll"},
    })
    verdict = tb.bind_block(li, "multi_year_delinquent_tax", li.raw["multi_year_delinquent_tax"])
    assert verdict == "no_evidence"
    assert verdict not in tb.BOUND


def test_enrich_respects_the_disable_env_var(monkeypatch):
    monkeypatch.setenv("FORECLOSURE_CATALIS_MYDT", "0")
    import importlib
    import foreclosure_scraper.enrichment_catalis_multiyear_tax as mod
    importlib.reload(mod)
    try:
        li = _li(raw={"catalis_roll": _cr(years=[2023, 2024, 2025])})
        stats = mod.enrich_catalis_multiyear_tax([li], today=TODAY)
        assert stats["eligible"] == 0
        assert "multi_year_delinquent_tax" not in li.raw
    finally:
        monkeypatch.delenv("FORECLOSURE_CATALIS_MYDT", raising=False)
        importlib.reload(mod)
