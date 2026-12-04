"""Florence SC assessor-card adapter: parser pinned to real cards captured 2026-12-04."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

from foreclosure_scraper.assessor_cards import florence_sc as fl
from foreclosure_scraper import enrichment_assessor_card as eac

FIX = Path(__file__).parent / "fixtures"


def test_residential_card():
    r = fl.parse_card((FIX / "florence_card_residential.txt").read_text())
    assert r.living_sqft == 2424 and r.year_built == 1958
    assert r.bedrooms == 3 and r.bathrooms == 2
    assert r.market_value == 115971.54
    assert r.sales[0].price == 80000 and r.sales[0].book == "0864" and r.sales[0].page == "0990"
    assert r.sales[0].sale_date == "2020-07"


def test_commercial_card_sums_buildings_and_orders_sales():
    r = fl.parse_card((FIX / "florence_card_commercial.txt").read_text())
    assert r.living_sqft == 2400 + 4600 + 4600 + 2400
    assert r.year_built == 1993 and r.market_value == 398937.35
    assert r.sales[0].price == 150000 and r.sales[0].sale_date == "2003-04"


def test_missing_parcel_is_none_not_zero():
    assert fl.parse_card("<html>Property Card Record for MBP: 99999-99-999</html>") is None
    assert fl.parse_card("") is None


def test_mbp_key_forms():
    mk = lambda p: fl.mbp(SimpleNamespace(parcel_id=p))
    assert mk("1012-01-215") == ("01012", "01", "215")
    assert mk("90046-09-013") == ("90046", "09", "013")
    assert mk("9004609013") == ("90046", "09", "013")
    assert mk("") is None and mk("abc") is None


def test_adapter_registered():
    assert ("SC", "Florence") in eac._adapters()
