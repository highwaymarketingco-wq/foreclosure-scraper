"""Tests for enrichment_currituck_multiyear_tax.py -- pure build_block/build_two_year_block
logic, the fixed-width parcel index, eligibility, and an end-to-end enrich pass against two
synthetic (not live-fetched) year files, mirroring enrichment_gaston_multiyear_tax's own test
shape. No network: get_text is monkeypatched throughout."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from foreclosure_scraper import enrichment_currituck_multiyear_tax as mod
from foreclosure_scraper.models import Listing

# Real byte positions (1-indexed inclusive) from the county's own published layout PDF.
_REC_TYPE = (1, 1)
_TAX_YEAR4 = (209, 212)
_DU_AMT1 = (730, 741)
_DU_AMT3 = (756, 767)
_PARCEL = (2054, 2083)
_LINE_LEN = 2083


def _make_line(rec_type: str, tax_year4: str, du_amt1_cents: int, du_amt3_cents: int,
               parcel: str) -> str:
    """Build one synthetic fixed-width record, blank elsewhere, with exactly the fields this
    module reads placed at their real byte positions."""
    chars = [" "] * _LINE_LEN

    def put(span: tuple[int, int], value: str, *, rjust: bool = False) -> None:
        start, end = span
        width = end - start
        value = value[:width + 1]
        value = value.rjust(width + 1, "0") if rjust else value.ljust(width + 1)
        chars[start - 1:end] = list(value)

    put(_REC_TYPE, rec_type)
    put(_TAX_YEAR4, tax_year4)
    put(_DU_AMT1, str(du_amt1_cents), rjust=True)
    put(_DU_AMT3, str(du_amt3_cents), rjust=True)
    put(_PARCEL, parcel)
    return "".join(chars)


def test_make_line_round_trips_through_module_field_reader():
    line = _make_line("R", "2026", 471284, 971701, "007000000970000")
    assert mod._field(line, mod._REC_TYPE) == "R"
    assert mod._field(line, mod._TAX_YEAR4) == "2026"
    assert mod._money(mod._field(line, mod._DU_AMT1)) == 4712.84
    assert mod._money(mod._field(line, mod._DU_AMT3)) == 9717.01
    assert mod._field(line, mod._PARCEL).strip() == "007000000970000"


def test_money_blank_is_none_not_zero():
    assert mod._money("            ") is None
    assert mod._money("") is None


def test_money_handles_zero_and_real_value():
    assert mod._money("000000000000") == 0.0
    assert mod._money("000000083946") == 839.46


def test_index_real_estate_by_parcel_skips_personal_property_and_zero_due():
    text = "\n".join([
        _make_line("R", "2026", 100000, 200000, "007000000970000"),
        _make_line("P", "2026", 500000, 500000, "999999999990000"),  # PP, skipped
        _make_line("R", "2026", 0, 0, "111111111110000"),  # zero due, skipped
        _make_line("R", "2026", 50000, 50000, "007000000970000"),  # same parcel, last wins
    ])
    idx = mod._index_real_estate_by_parcel(text, 2026)
    assert "999999999990000" not in idx
    assert "111111111110000" not in idx
    key = mod._normalize_parcel("007000000970000") or "007000000970000"
    assert idx[key] == 500.0


def test_build_block_none_below_min_years():
    assert mod.build_block("007000000970000", [{"year": 2026, "unpaid": 100.0}]) is None


def test_build_block_none_when_nothing_matured():
    far_future_bills = [{"year": 2099, "unpaid": 100.0}, {"year": 2100, "unpaid": 100.0}]
    assert mod.build_block("007000000970000", far_future_bills,
                            today=date(2026, 12, 15)) is None


def test_build_block_real_two_year_shape():
    bills = [{"year": 2025, "unpaid": 5004.17}, {"year": 2026, "unpaid": 4712.84}]
    block = mod.build_block("007000000970000", bills, today=date(2026, 12, 15))
    assert block is not None
    assert block["years"] == [2025, 2026]
    assert block["per_year"] == {"2025": 5004.17, "2026": 4712.84}
    assert block["matured_years"] == [2025]
    assert block["total_due"] == pytest.approx(9717.01)
    assert block["matured_owed"] == pytest.approx(5004.17)
    assert block["source"] == "currituck_tax_billing_file"
    assert block["layers"] == ["currituck_tax_billing_file"]
    assert block["parcel_key"] == mod._normalize_parcel("007000000970000")


def test_build_two_year_block_false_when_only_one_year_matured():
    bills = [{"year": 2025, "unpaid": 5004.17}, {"year": 2026, "unpaid": 4712.84}]
    block = mod.build_two_year_block(bills, today=date(2026, 12, 15))
    assert block["is_two_year_plus"] is False
    assert block["years"] == 1
    assert block["oldest_year"] == 2025


def test_build_two_year_block_true_once_both_years_matured():
    bills = [{"year": 2024, "unpaid": 500.0}, {"year": 2025, "unpaid": 600.0}]
    block = mod.build_two_year_block(bills, today=date(2026, 12, 15))
    assert block["is_two_year_plus"] is True
    assert block["years"] == 2
    assert block["oldest_year"] == 2024


def _listing(parcel_id: str, county: str = "Currituck", state: str = "NC") -> Listing:
    return Listing(source="test", source_url="https://example.test", listing_type="unknown",
                    street_address="1 Test Rd", city="Test", state=state, county=county,
                    parcel_id=parcel_id, raw={})


def test_eligible_requires_currituck_nc_with_parcel_and_not_already_done():
    assert mod._eligible(_listing("007000000970000")) is True
    assert mod._eligible(_listing("007000000970000", county="Dare")) is False
    assert mod._eligible(_listing("007000000970000", state="SC")) is False
    li = _listing("")
    assert mod._eligible(li) is False
    li2 = _listing("007000000970000")
    li2.raw["multi_year_delinquent_tax"] = {"years": [2025, 2026]}
    assert mod._eligible(li2) is False


def test_enrich_end_to_end_two_synthetic_files(monkeypatch):
    parcel = "007000000970000"
    text_2025 = _make_line("R", "2025", 300000, 500417, parcel)
    text_2026 = _make_line("R", "2026", 300000, 471284, parcel)

    async def fake_get_text(url, timeout=60.0):
        if "2025-tax-billing-file" in url:
            return text_2025
        if "2026-tax-billing-file" in url:
            return text_2026
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(mod, "get_text", fake_get_text)

    li = _listing(parcel)
    stats = asyncio.run(mod.enrich_currituck_multiyear_tax([li], today=date(2026, 12, 15)))

    assert stats["eligible"] == 1
    assert stats["qualified"] == 1
    assert stats["two_year_written"] == 1
    assert stats["files_fetched"] == 2
    assert stats["files_missing"] == 0

    block = li.raw["multi_year_delinquent_tax"]
    assert block["years"] == [2025, 2026]
    assert block["per_year"] == {"2025": 5004.17, "2026": 4712.84}
    two_year = li.raw["two_year_delinquent"]
    assert two_year["is_two_year_plus"] is False  # 2026 hasn't matured yet as of this date


def test_enrich_skips_rows_with_no_overlap_in_either_file(monkeypatch):
    other_parcel = "999999999990000"
    text_2025 = _make_line("R", "2025", 300000, 500000, other_parcel)
    text_2026 = _make_line("R", "2026", 300000, 470000, other_parcel)

    async def fake_get_text(url, timeout=60.0):
        return text_2025 if "2025" in url else text_2026

    monkeypatch.setattr(mod, "get_text", fake_get_text)

    li = _listing("007000000970000")  # not in either synthetic file
    stats = asyncio.run(mod.enrich_currituck_multiyear_tax([li], today=date(2026, 12, 15)))
    assert stats["eligible"] == 1
    assert stats["qualified"] == 0
    assert "multi_year_delinquent_tax" not in li.raw
    assert "two_year_delinquent" not in li.raw


def test_enrich_handles_missing_year_file_gracefully(monkeypatch):
    parcel = "007000000970000"
    text_2026 = _make_line("R", "2026", 300000, 500000, parcel)

    async def fake_get_text(url, timeout=60.0):
        if "2025" in url:
            raise RuntimeError("404 not found")
        return text_2026

    monkeypatch.setattr(mod, "get_text", fake_get_text)

    li = _listing(parcel)
    stats = asyncio.run(mod.enrich_currituck_multiyear_tax([li], today=date(2026, 12, 15)))
    assert stats["files_fetched"] == 1
    assert stats["files_missing"] == 1
    # Only one year's data available -- can't clear MIN_YEARS, no crash either.
    assert stats["qualified"] == 0
    assert li.raw.get("two_year_delinquent", {}).get("is_two_year_plus") is False


def test_enrich_disabled_via_env_returns_empty_stats(monkeypatch):
    monkeypatch.setattr(mod, "ENABLED", False)

    async def fake_get_text(url, timeout=60.0):
        raise AssertionError("should never fetch when disabled")

    monkeypatch.setattr(mod, "get_text", fake_get_text)

    li = _listing("007000000970000")
    stats = asyncio.run(mod.enrich_currituck_multiyear_tax([li]))
    assert stats["eligible"] == 0
    assert stats["files_fetched"] == 0
    assert "multi_year_delinquent_tax" not in li.raw
