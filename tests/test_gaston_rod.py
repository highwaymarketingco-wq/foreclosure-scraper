"""Offline tests for the Gaston ROD lien-existence enricher (parser + classifier).

Uses a captured-shape DevExpress grid fixture so CI never hits the network.
"""
import pytest

from foreclosure_scraper import enrichment_gaston_rod as GR
from foreclosure_scraper.enrichment_gaston_rod import (
    parse_rows, classify, _body, _name_parts, _wall_reason, GastonWall,
    _seed, search_instruments, enrich_gaston_rod,
)

SAMPLE = """
<tr id="gridTrad_DXDataRow0" class="dxgvDataRow dx_grid_row">
<td class="dx_grid_cell Cell_Date dxgv" style="font-size:12pt;">01/02/2020</td>
<td class="dx_grid_cell Cell_Kind dxgv" style="font-size:12pt;">D/T</td>
<td class="dx_grid_cell Cell_Grantor dxgv" style="font-size:12pt;">COLONIAL OAKS APARTMENTS</td>
<td class="dx_grid_cell Cell_Grantee dxgv" style="font-size:12pt;">BANK OF AMERICA</td>
<td title="[ MTG ]" class="dx_grid_cell Cell_Description dxgv">[ MTG ]</td>
<td class="dx_grid_cell Cell_DocNo dxgv"><span class='pointer' onclick='x'>0001234567</span></td>
<td class="dx_grid_cell Cell_Book dxgv">5012</td>
<td class="dx_grid_cell Cell_Page dxgv">221</td>
</tr>
<tr id="gridTrad_DXDataRow1" class="dxgvDataRow dx_grid_row">
<td class="dx_grid_cell Cell_Date dxgv">03/04/2019</td>
<td class="dx_grid_cell Cell_Kind dxgv">DEED</td>
<td class="dx_grid_cell Cell_Grantor dxgv">SMITH JOHN</td>
<td class="dx_grid_cell Cell_Grantee dxgv">COLONIAL OAKS APARTMENTS</td>
<td class="dx_grid_cell Cell_Description dxgv">[ WD ]</td>
<td class="dx_grid_cell Cell_DocNo dxgv"><span>0001234500</span></td>
<td class="dx_grid_cell Cell_Book dxgv">4900</td>
<td class="dx_grid_cell Cell_Page dxgv">10</td>
</tr>
"""


def test_parse_rows():
    rows = parse_rows(SAMPLE)
    assert len(rows) == 2
    assert rows[0]["kind"] == "D/T"
    assert rows[0]["grantor"] == "COLONIAL OAKS APARTMENTS"
    assert rows[0]["grantee"] == "BANK OF AMERICA"
    assert rows[0]["book"] == "5012" and rows[0]["page"] == "221"
    assert rows[1]["kind"] == "DEED"


def test_classify_mortgage():
    c = classify(parse_rows(SAMPLE))
    assert c["instrument_count"] == 2
    assert c["has_mortgage"] is True          # D/T => deed of trust
    assert c["kinds"].get("D/T") == 1
    assert c["has_adverse_lien"] is False


def test_classify_adverse():
    c = classify([{"kind": "JUDG", "description": "TAX LIEN"}])
    assert c["has_adverse_lien"] is True
    assert "JUDG" in c["adverse_types"]


def test_parse_empty():
    assert parse_rows("") == []
    assert parse_rows("<html>Object reference not set</html>") == []


def test_name_parts():
    assert _name_parts("SMITH, JOHN") == ("SMITH", "JOHN")
    assert _name_parts("COLONIAL OAKS APARTMENTS") == ("COLONIAL OAKS APARTMENTS", "")


def test_body_encodes_name():
    b = _body("SMITH", "JOHN")
    assert "MultiNameLast%5B%5D=SMITH" in b
    assert "MultiNameGiven%5B%5D=JOHN" in b
    assert "MatchType=beginswith" in b
    assert "DXScript" not in b   # robust: no app-version tokens


def test_wall_reason_flags_a_block_status():
    assert _wall_reason(403, "") == "HTTP 403"
    assert _wall_reason(503, "") == "HTTP 503"
    assert _wall_reason(200, "") is None


def test_wall_reason_flags_a_cloudflare_challenge_page_even_on_200():
    assert _wall_reason(200, "<title>Just a moment...</title>") == "challenge, CAPTCHA or login page"
    assert _wall_reason(200, "<title>Attention Required! | Cloudflare</title>") is not None


class _FakeResp:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


class _FakeSession:
    """A minimal stand-in for curl_cffi's AsyncSession: queued (status, text) replies."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = 0

    async def get(self, url, **kw):
        self.calls += 1
        status, text = self._replies.pop(0)
        return _FakeResp(status, text)

    async def post(self, url, **kw):
        self.calls += 1
        status, text = self._replies.pop(0)
        return _FakeResp(status, text)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
async def test_seed_raises_gaston_wall_on_a_403_instead_of_reporting_success():
    s = _FakeSession([(403, "<title>Attention Required! | Cloudflare</title>"), (200, "")])
    with pytest.raises(GastonWall):
        await _seed(s)


@pytest.mark.asyncio
async def test_seed_returns_true_on_two_clean_gets():
    s = _FakeSession([(200, "ok"), (200, "ok")])
    assert await _seed(s) is True


@pytest.mark.asyncio
async def test_search_instruments_raises_gaston_wall_on_a_challenge_mid_run():
    s = _FakeSession([(403, "<title>Just a moment...</title>")])
    with pytest.raises(GastonWall):
        await search_instruments(s, "SMITH")


@pytest.mark.asyncio
async def test_search_instruments_still_treats_a_genuine_empty_result_as_no_rows():
    s = _FakeSession([(200, "<html>Object reference not set</html>")])
    assert await search_instruments(s, "SMITH") == []


class _FakePage:
    """Stands in for the Playwright page _PageSession wraps: queued (status, text)
    replies to page.evaluate(), same shape _FakeSession queued to .get()/.post()."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = 0

    async def evaluate(self, _script, _arg=None):
        self.calls += 1
        status, text = self._replies.pop(0)
        return {"status": status, "text": text}


async def _fake_run_stealthy_factory(page):
    """Returns a _run_stealthy replacement that calls page_action with a fixed
    fake page instead of launching a real Cloudflare-solving browser."""
    async def _fake_run_stealthy(page_action):
        await page_action(page)
    return _fake_run_stealthy


@pytest.mark.asyncio
async def test_enrich_gaston_rod_stops_immediately_on_a_walled_seed(monkeypatch):
    from types import SimpleNamespace

    page = _FakePage([(403, "<title>Attention Required! | Cloudflare</title>")])
    monkeypatch.setattr(GR, "_run_stealthy", await _fake_run_stealthy_factory(page))
    monkeypatch.setenv("FORECLOSURE_GASTON_ROD", "1")
    li = SimpleNamespace(state="NC", county="Gaston", owner_name="SMITH, JOHN", raw={})
    stats = await enrich_gaston_rod([li])
    assert stats["error"] == "walled"
    assert "HTTP 403" in stats["wall_reason"]
    assert stats["searched"] == 0   # never attempted a single lookup once the seed was walled


@pytest.mark.asyncio
async def test_enrich_gaston_rod_stops_after_the_first_walled_lookup_not_the_whole_queue(monkeypatch):
    from types import SimpleNamespace

    # 2 clean GETs for _seed(), then the first search POST hits a Cloudflare page.
    page = _FakePage([
        (200, "ok"), (200, "ok"),
        (403, "<title>Attention Required! | Cloudflare</title>"),
    ])
    monkeypatch.setattr(GR, "_run_stealthy", await _fake_run_stealthy_factory(page))
    monkeypatch.setenv("FORECLOSURE_GASTON_ROD", "1")
    targets = [SimpleNamespace(state="NC", county="Gaston", owner_name=f"SMITH, J{i}", raw={})
               for i in range(5)]
    stats = await enrich_gaston_rod(targets)
    assert stats["error"] == "walled"
    assert stats["searched"] == 0   # the wall hit on the very first lookup
    assert stats["targets"] == 5    # but the queue itself was never trimmed


@pytest.mark.asyncio
async def test_enrich_gaston_rod_records_a_real_match_end_to_end(monkeypatch):
    from types import SimpleNamespace

    page = _FakePage([(200, "ok"), (200, "ok"), (200, SAMPLE)])
    monkeypatch.setattr(GR, "_run_stealthy", await _fake_run_stealthy_factory(page))
    monkeypatch.setenv("FORECLOSURE_GASTON_ROD", "1")
    li = SimpleNamespace(state="NC", county="Gaston", owner_name="SMITH, JOHN", raw={})
    stats = await enrich_gaston_rod([li])
    assert "error" not in stats
    assert stats["searched"] == 1
    assert stats["with_instruments"] == 1
    assert stats["with_mortgage"] == 1
    assert "rod" not in li.raw          # a name search is a candidate, not a finding (2026-12-23)
    assert li.raw["rod_candidates"]["instrument_count"] == 2


@pytest.mark.asyncio
async def test_enrich_gaston_rod_stamps_a_genuine_empty_result_too(monkeypatch):
    """FIXED 2026-11-25: a genuine 'searched, found nothing' result used to be
    silently dropped (`if not rows: continue`), leaving li.raw with no 'rod' key
    at all -- indistinguishable from 'never checked'. Confirmed live via
    logs/gaston_rod_batch_continuous.log: 72 of 73 real cron runs found 0
    instruments, and because nothing ever got stamped, the SAME small set of
    early-stream rows got re-selected and re-searched every 10 minutes for over
    a day, with near-zero real progress on the other ~24,500 target rows.
    classify([]) must now get written just like a real match does."""
    from types import SimpleNamespace

    page = _FakePage([(200, "ok"), (200, "ok"), (200, "<html>Object reference not set</html>")])
    monkeypatch.setattr(GR, "_run_stealthy", await _fake_run_stealthy_factory(page))
    monkeypatch.setenv("FORECLOSURE_GASTON_ROD", "1")
    li = SimpleNamespace(state="NC", county="Gaston", owner_name="NOBODY, HOME", raw={})
    stats = await enrich_gaston_rod([li])
    assert "error" not in stats
    assert stats["searched"] == 1
    assert stats["with_instruments"] == 0
    assert "rod_candidates" in li.raw, "a genuine zero-hit result must still be stamped, or it looks unchecked forever"
    assert "rod" not in li.raw
    assert li.raw["rod_candidates"]["instrument_count"] == 0
    assert li.raw["rod_candidates"]["has_mortgage"] is False
    assert li.raw["rod_candidates"]["has_adverse_lien"] is False
