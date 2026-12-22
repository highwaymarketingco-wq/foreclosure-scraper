"""2026-12-22: append_new_rows()/_to_dict()/_slim_raw() only keeps a raw sub-key
registered in RAW_KEEP -- board_category and list_price were never registered,
so both were silently dropped on every newly appended row (patch_existing_rows/
patch_rows_by_id don't go through _slim_raw, so an existing-row patch was always
fine; only a fresh append lost them). Found the hard way on 188 rows landed
earlier today across all three machines. This guards the fix: RAW_KEEP must
keep both, and a Listing that goes through the same append-time encoding
(_to_dict) must come out the other side with them intact."""
from __future__ import annotations

from foreclosure_scraper.models import Listing
from foreclosure_scraper.web_artifact import RAW_KEEP, _to_dict


def test_raw_keep_registers_board_category_and_list_price():
    assert RAW_KEEP.get("board_category") == "*"
    assert RAW_KEEP.get("list_price") == "*"
    assert RAW_KEEP.get("caution_flag") == "*"


def test_appended_row_keeps_board_category_and_list_price():
    li = Listing.model_validate({
        "source": "reo.vrm_va_reo",
        "source_url": "https://example.com/case",
        "listing_type": "reo",
        "state": "NC",
        "raw": {
            "board_category": "bank_owned",
            "list_price": 214000,
            "not_a_lead_reason": "bank-owned (REO), own category",
        },
    })
    d = _to_dict(li)
    assert d["raw"]["board_category"] == "bank_owned"
    assert d["raw"]["list_price"] == 214000
    assert d["raw"]["not_a_lead_reason"] == "bank-owned (REO), own category"
