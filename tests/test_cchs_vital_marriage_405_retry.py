"""2026-12-15: Lincoln (us4) and Cleveland (us5) both 405 on a plain GET to
vitalrecordsservice.asp -- NOT the us4-wide SearchService.asp quirk (Cleveland isn't
us4), a separate per-tenant recurrence on this separate vital-records service. `cmd=search`
retries cleanly via a fresh POST; `cmd=getpage` does not (confirmed live: a bare, un-cookied
POST 500s on Cleveland and returns an empty-content "error occurred" body on Lincoln) -- it
needs the SAME session/cookies the preceding search call set. CchsVitalMarriageReader's
_get_or_post() is the fix: retry a 405 via self.client.post() to the identical url, never a
throwaway client, so the TerminalID cookie the search call sets carries over. These tests
cover that retry branch with no network (self.client is a fake PoliteClient-shaped stub).
"""
from __future__ import annotations

from datetime import date

import pytest

from foreclosure_scraper.rod import county_sweeps as CS
from foreclosure_scraper.rod import nc_polite
from foreclosure_scraper.rod.nc_polite import Page


@pytest.fixture(autouse=True)
def _reset_wall_registry():
    nc_polite.reset_state()
    yield
    nc_polite.reset_state()


class _FakeClient:
    """Stands in for PoliteClient: records calls, answers from a canned script."""

    def __init__(self, script: dict[str, list[Page]]):
        self.script = script
        self.calls: list[tuple[str, str]] = []  # (method, url)
        self.platform, self.state, self.county = "test", "NC", "Burke"

    def get(self, url: str, headers=None):
        self.calls.append(("GET", url))
        return self.script["get"].pop(0)

    def post(self, url: str, data=None, headers=None):
        self.calls.append(("POST", url))
        return self.script["post"].pop(0)


def _reader(client: _FakeClient) -> CS.CchsVitalMarriageReader:
    return CS.CchsVitalMarriageReader("Burke", client=client)


def test_get_or_post_returns_the_get_response_when_not_a_405():
    client = _FakeClient({"get": [Page(200, "u", "u", "<ok/>")], "post": []})
    reader = _reader(client)
    page = reader._get_or_post("https://x.example/vitalrecordsservice.asp?cmd=search", {})
    assert page.status == 200 and page.text == "<ok/>"
    assert client.calls == [("GET", "https://x.example/vitalrecordsservice.asp?cmd=search")]


def test_get_or_post_retries_a_405_via_post_on_the_same_client():
    url = "https://x.example/vitalrecordsservice.asp?cmd=getpage&pagenumber=1"
    client = _FakeClient({
        "get": [Page(405, url, url, "405 - HTTP verb used to access this page is not allowed")],
        "post": [Page(200, url, url, "<GetPageResponse><PageResults/></GetPageResponse>")],
    })
    reader = _reader(client)
    page = reader._get_or_post(url, {"X-Requested-With": "XMLHttpRequest"})
    assert page.status == 200 and "GetPageResponse" in page.text
    assert client.calls == [("GET", url), ("POST", url)]


def test_get_or_post_never_calls_post_when_get_already_works():
    client = _FakeClient({"get": [Page(200, "u", "u", "<ok/>")], "post": []})
    reader = _reader(client)
    reader._get_or_post("https://x.example/vitalrecordsservice.asp?cmd=search", {})
    assert client.calls == [("GET", "https://x.example/vitalrecordsservice.asp?cmd=search")]


def test_get_or_post_does_not_retry_a_non_405_status():
    client = _FakeClient({"get": [Page(500, "u", "u", "server error")], "post": []})
    reader = _reader(client)
    page = reader._get_or_post("https://x.example/vitalrecordsservice.asp?cmd=search", {})
    assert page.status == 500
    assert client.calls == [("GET", "https://x.example/vitalrecordsservice.asp?cmd=search")]


def test_read_recovers_a_405_on_both_search_and_getpage_via_the_same_client():
    """End-to-end through read(): both calls a real Lincoln/Cleveland run hits (search,
    then one getpage per page) recover via POST on the SAME client, matching the live fix."""
    search_resp = Page(405, "s", "s", "405")
    search_post = Page(200, "s", "s",
                        "<VitalSearchResponse><VitalType>MARRIAGES</VitalType>"
                        "<recordcount>1</recordcount></VitalSearchResponse>")
    page_resp = Page(405, "p", "p", "405")
    def _f(tag: str, val: str) -> str:
        return f"<{tag}><![CDATA[{val}]]></{tag}>"

    page_post = Page(200, "p", "p",
                      '<?xml version="1.0"?><GetPageResponse><PageResults><r>'
                      + _f("sn", "1") + _f("da", "06/09/2024") + _f("li", "05/01/2024")
                      + _f("dn", "20240232") + _f("bk", "156") + _f("pg", "274")
                      + _f("bs", "ABBOTT") + _f("bg", "TERRI ANN")
                      + _f("gs", "LABRAKE") + _f("gg", "JEREMIAH")
                      + "</r></PageResults></GetPageResponse>")
    client = _FakeClient({"get": [search_resp, page_resp], "post": [search_post, page_post]})
    reader = _reader(client)
    rows, overflow = reader.read(date(2024, 6, 1), date(2024, 6, 30))
    assert overflow is False
    assert len(rows) == 1 and rows[0]["i"] == "20240232"
    methods = [m for m, _ in client.calls]
    assert methods == ["GET", "POST", "GET", "POST"]
    assert "cmd=search" in client.calls[0][1] and "cmd=search" in client.calls[1][1]
    assert "cmd=getpage" in client.calls[2][1] and "cmd=getpage" in client.calls[3][1]
