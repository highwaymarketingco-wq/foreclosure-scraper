"""Two copies of one parcel from two cycles of a yearly tax-sale list merge into the LATER
cycle in every place the cycle shows (2026-12-23, Charleston: 996 rows)."""
from datetime import datetime

import pytest

from foreclosure_scraper.models import Listing, ListingType


def _pdf():
    return Listing(source="counties_sc.charleston_delinquent_tax", source_url="https://x.example/list.pdf",
                   listing_type=ListingType.TAX_SALE, state="SC", county="Charleston",
                   parcel_id="4600801165", sale_date=datetime(2025, 12, 8),
                   redemption_deadline=datetime(2026, 12, 8),
                   raw={"charleston_delinquent_tax": {"pin": "4600801165", "sale_date": "2025-12-08",
                                                       "total_due": 900.0, "page": 12},
                        "tax_owed": {"balance": 900.0, "year": 2024, "source": "pdf"}})


def _xlsx():
    return Listing(source="counties_sc.charleston_tax_sale_xlsx", source_url="https://x.example/list.xlsx",
                   listing_type=ListingType.TAX_SALE, state="SC", county="Charleston",
                   parcel_id="4600801165", sale_date=datetime(2026, 11, 9),
                   raw={"charleston_delinquent_tax": {"pin": "4600801165", "sale_date": "2026-11-09",
                                                       "total_due": 1450.0, "list_xlsx": "https://x.example/list.xlsx"},
                        "tax_owed": {"balance": 1450.0, "year": 2025, "source": "xlsx"}})


@pytest.mark.parametrize("order", ["pdf_first", "xlsx_first"])
def test_all_cycle_fields_read_the_later_cycle_whichever_row_is_the_base(order):
    a, b = (_pdf(), _xlsx()) if order == "pdf_first" else (_xlsx(), _pdf())
    out = a.merge(b)
    block = out.raw["charleston_delinquent_tax"]
    assert out.sale_date == datetime(2026, 11, 9)
    assert block["sale_date"] == "2026-11-09" and block["total_due"] == 1450.0
    assert out.raw["tax_owed"]["year"] == 2025 and out.raw["tax_owed"]["balance"] == 1450.0
    # last cycle's deadline is not kept beside this cycle's sale
    assert out.redemption_deadline is None
    assert block["page"] == 12  # a leaf only the older copy has is kept
    hist = out.raw["_volatile_history"]
    assert hist["redemption_deadline"][0]["value"].startswith("2026-12-08")


def test_the_newer_copys_own_deadline_is_taken_with_its_sale_date():
    x = _xlsx()
    x.redemption_deadline = datetime(2027, 11, 9)
    out = _pdf().merge(x)
    assert (out.sale_date, out.redemption_deadline) == (datetime(2026, 11, 9), datetime(2027, 11, 9))


def test_same_cycle_copies_merge_as_before():
    a, b = _xlsx(), _xlsx()
    b.raw["charleston_delinquent_tax"]["total_due"] = 1500.0
    out = a.merge(b)
    assert out.sale_date == datetime(2026, 11, 9) and "_volatile_history" not in out.raw
