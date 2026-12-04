"""Marion County SC tax-sale advertisement parser (counties_sc.marion_tax_sale_advertisement).

Fixtures are verbatim slices of the live files fetched 2026-12-04 from marionsc.org.
"""
import asyncio
from pathlib import Path
from unittest.mock import patch

from foreclosure_scraper.models import ListingType, PropertyKind
from foreclosure_scraper.scrapers.counties_sc import marion_tax_sale_advertisement as m

FX = Path(__file__).parent / "fixtures"
REAL = (FX / "marion_real_adv_sample.txt").read_text()
MH = (FX / "marion_mh_adv_sample.txt").read_text()

PAGE = ('<a href="https://www.marionsc.org/real adv (1).txt">Pg 2</a>'
        '<a href="https://www.marionsc.org/mh adv (3).txt">Pg 3</a>')


def test_real_rows_and_columns():
    rows = m.parse_advertisement(REAL, "real")
    assert len(rows) == 14
    by = {r["item"]: r for r in rows}
    assert by["000039"]["total_due"] == 431.82 and by["000039"]["lots"] == 1
    assert by["000062"]["bldg"] == 1 and by["000062"]["total_due"] == 1468.59
    assert by["000986"]["acres"] == 12.44 and by["000986"]["lots"] is None
    assert by["000987"]["bldg"] == 2
    assert by["027367"]["total_due"] == 15654.0
    assert all(r["tax_year"] == 2025 for r in rows)


def test_long_name_single_space_before_tms_is_kept():
    line = " 011210 HENNECY RICHARD G & FRANK M JR 421-14-10-000-000               1                  229.71"
    (r,) = m.parse_advertisement("TAX YEAR-2025\n" + line, "real")
    assert r["owner"] == "HENNECY RICHARD G & FRANK M JR"
    assert r["tms"] == "421-14-10-000-000" and r["total_due"] == 229.71


def test_mh_rows():
    rows = m.parse_advertisement(MH, "mh")
    by = {r["item"]: r for r in rows}
    assert by["000142"]["total_due"] == 392.51 and by["000142"]["unit_note"] is None
    assert by["000144"]["total_due"] == 1509.34
    assert by["000144"]["unit_note"] == "'73 & '71 MH 12X60"
    assert by["001006"]["total_due"] == 4580.29


def test_unexpected_layout_yields_nothing():
    assert m.parse_advertisement("<html>moved</html>", "real") == []


def test_find_links_quotes_spaces():
    links = m._find_links(PAGE)
    assert links["real"].endswith("real%20adv%20%281%29.txt") or "real%20adv" in links["real"]
    assert "mh%20adv" in links["mh"]


def test_fetch_builds_listings():
    async def fake_text(url, **kw):
        return PAGE

    async def fake_bytes(url, **kw):
        return (MH if "mh" in url else REAL).encode("latin-1")

    with patch.object(m, "get_text", fake_text), patch.object(m, "get_bytes", fake_bytes):
        out = list(asyncio.run(m.MarionTaxSaleAdvertisement().fetch()))
    assert len(out) == 14 + 6
    assert all(o.listing_type == ListingType.TAX_SALE and o.county == "Marion" and o.state == "SC" for o in out)
    assert all(o.source == "counties_sc.marion_tax_sale_advertisement" for o in out)
    mh = [o for o in out if o.raw["marion_tax_sale_advertisement"]["list"] == "mh"]
    assert mh and all(o.property_kind == PropertyKind.MOBILE for o in mh)


def test_fetch_page_failure_returns_empty():
    async def boom(url, **kw):
        raise RuntimeError("down")

    with patch.object(m, "get_text", boom):
        assert list(asyncio.run(m.MarionTaxSaleAdvertisement().fetch())) == []
