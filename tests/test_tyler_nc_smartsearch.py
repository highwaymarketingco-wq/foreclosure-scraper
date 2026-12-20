"""Fixture tests for the NC Smart Search HTTP path (fixtures are live captures, 2026-12-19)."""
from datetime import date
from pathlib import Path

from foreclosure_scraper import tyler_nc_smartsearch as t
from foreclosure_scraper.scrapers.counties_nc.nc_ecourts_estates import _row_to_listing

FX = Path(__file__).parent / "fixtures"


def _rd(n):
    return (FX / n).read_text()


def test_goku_props_has_key_iv_context_and_script_urls():
    g = t.parse_goku_props(_rd("nc_waf_challenge.html"))
    assert g and g["key"] and g["iv"] and g["context"]
    assert g["key"] != g["iv"]  # the old bug: iv was sent as the sitekey
    assert g["challenge_js"].endswith("challenge.js") and g["captcha_js"].endswith("captcha.js")
    assert t.is_waf_challenge(405, _rd("nc_waf_challenge.html"))


def test_results_rows_parsed_with_real_dom():
    p = t.parse_results(_rd("nc_smartsearch_results.html"))
    assert p.state == "rows" and len(p.rows) == 3
    assert p.total == 200 and p.capped is True
    r = p.rows[0]
    assert r["caseNumber"].startswith("26E") and r["caseNumber"].endswith("-100")
    assert "ESTATE OF" in r["style"].upper() and r["filed"] and "Estate" in r["caseType"]
    assert "Clerk of Superior Court" in r["location"]


def test_empty_and_error_are_not_confused_with_unknown():
    assert t.parse_results(_rd("nc_smartsearch_empty.html")).state == "empty"
    assert t.parse_results(_rd("nc_smartsearch_error.html")).state == "error"
    assert t.parse_results("<html>surprise</html>").state == "unknown"  # never read as empty


def test_hit_maps_to_listing():
    hit = t.parse_results(_rd("nc_smartsearch_results.html")).rows[0]
    li = _row_to_listing(t.hit_to_row(hit, "Buncombe"), "counties_nc.nc_ecourts_estates")
    assert li is not None and li.case_number == hit["caseNumber"] and li.owner_name


def test_form_uses_single_county_and_year_wildcard():
    f = t.build_form({"a": "b"}, criteria="26E0*", county="Buncombe",
                     start=date(2026, 1, 1), end=date(2026, 2, 1))
    assert f["caseCriteria.CourtLocation"] == "Buncombe County" and "," not in f["caseCriteria.CourtLocation"]
    assert f["caseCriteria.FileDateStart"] == "01/01/2026" and f["caseCriteria.CaseType"] == "Estates"
    w = t.windows_to_prefixes(date(2025, 11, 1), date(2026, 3, 1))
    assert [x[0] for x in w] == ["25E0*", "26E0*"]


class _Fake:
    """Capped when the window is longer than 10 days; bisection must cover every day."""
    def __init__(self):
        self.calls = 0

    def search(self, *, criteria, county, start, end, **kw):
        self.calls += 1
        days = (end - start).days + 1
        rows = [{"caseNumber": f"26E{d:06d}-100", "filed": ""} for d in
                range(start.toordinal(), end.toordinal() + 1)]
        capped = days > 10
        return [t.ResultsPage("rows", rows if not capped else rows[:5], len(rows), capped, (1, len(rows)))]


def test_capped_window_is_bisected_to_full_coverage():
    f = _Fake()
    hits, trunc = t.enumerate_county(f, "Buncombe", date(2026, 1, 1), date(2026, 3, 1))
    assert trunc == [] and len(hits) == 60  # every one of 60 days, none lost
    assert f.calls > 1
