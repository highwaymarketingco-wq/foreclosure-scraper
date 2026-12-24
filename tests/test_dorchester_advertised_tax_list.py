"""Dorchester advertised delinquent list (made-up rows)."""
from __future__ import annotations

from datetime import datetime

import pytest

from foreclosure_scraper.scrapers.counties_sc import dorchester_advertised_tax_list as d


def _page(rows, count=None, total=None):
    body = "".join(
        f'<tr><!--<td>{i}</td>--><td class="text">{n}</td><td class="text">{t}</td>'
        f'<td class="text right">{b} </td><td align="center">{y}</td></tr>'
        for i, (n, t, b, y) in enumerate(rows, 1))
    return ('<html><body><table class="mainlist"><tr><th>NAME</th><th>TMS#</th><th>NAME</th>'
            f'<th>NAME</th></tr>{body}</table><table><tr><td>TOTAL ACCOUNTS:</td>'
            f'<td>{len(rows) if count is None else count}</td><td></td><td>TOTAL BALANCE DUE:</td>'
            f'<td>{total or "1,160.13"}</td></tr></table></body></html>')


ROWS = [("EXAMPLE OWNER A", "111-01-02-003.000-C", "1,000.00", "2024"),
        ("EXAMPLE OWNER B", "222-00-00-004.000-C", "160.13", "")]


def test_parse_and_listing():
    a, b = d.parse(_page(ROWS))
    assert a["parcel_id"] == "111-01-02-003-000" and a["prior_years"] == [2024]
    assert b["balance"] == 160.13 and b["prior_years"] == []
    li = d.to_listing(a, datetime(2026, 12, 24))
    blk = li.raw["dorchester_advertised_tax_list"]
    assert blk["years_delinquent"] == 2 and blk["is_two_year_plus"]
    assert li.county == "Dorchester" and li.sale_date is None
    assert li.raw["tax_owed"]["balance"] == 1000.0
    assert not d.to_listing(b, datetime(2026, 12, 24)).raw[
        "dorchester_advertised_tax_list"]["is_two_year_plus"]


@pytest.mark.parametrize("html", [
    _page(ROWS, count=3), _page(ROWS, total="9.00"),
    _page([("EXAMPLE OWNER A", "not-a-tms", "1,160.13", "")]), "<html>Forbidden</html>"])
def test_disagreeing_page_emits_nothing(html):
    with pytest.raises(ValueError):
        d.parse(html)


def test_registered_and_dateless_ok():
    from foreclosure_scraper.main import DATELESS_OK_SOURCES
    from foreclosure_scraper.scrapers._registry import all_scrapers
    assert d.SLUG in {s.slug for s in all_scrapers()}
    assert d.SLUG in DATELESS_OK_SOURCES
