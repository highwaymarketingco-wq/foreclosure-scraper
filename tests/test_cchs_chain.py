"""Tests for rod/cchs.py's chain() (owner directive 2026-12-23: Burke/Cleveland deed-chain
wrapper, code only -- no live request against the real site is made anywhere in this file or
in building chain() itself; every _search_by_name_detailed()/_get_search_text() call here is
monkeypatched to a stub that returns hand-built RodDoc fixtures or a synthetic CchsWall, never
touching the network. The actual 10-row live trial is reserved for Hermes. Phase E item 5
(2026-12-23) added the walled-vs-empty distinction tests below, also code+tests only."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from foreclosure_scraper.rod import cchs  # noqa: E402
from foreclosure_scraper.rod.models import RodDoc  # noqa: E402
from foreclosure_scraper.rod.strict_binding import gate_chain_binding  # noqa: E402


def _doc(doc_type, date_str, book, page, grantor, grantee, grantors=None, grantees=None, notes=None):
    return RodDoc(
        county="Burke", state="NC", doc_type=doc_type,
        recorded_date=datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc),
        book=book, page=page, grantor=grantor, grantee=grantee, notes=notes,
        raw={"grantors": grantors or [grantor], "grantees": grantees or [grantee]},
    )


class _Li:
    def __init__(self, owner_name=None, legal_description=None, street_address=None):
        self.owner_name = owner_name
        self.legal_description = legal_description
        self.street_address = street_address


def test_non_cchs_county_returns_error_without_any_search():
    out = cchs.chain("Guilford", "SMITH JOHN", state="NC")
    assert out["status"] == "error"
    assert "not a cchs county" in out["reason"]


def test_sc_state_returns_error():
    out = cchs.chain("Burke", "SMITH JOHN", state="SC")
    assert out["status"] == "error"


def test_no_owner_name_short_circuits(monkeypatch):
    called = []

    async def stub(*a, **k):
        called.append(a)
        return [], None

    monkeypatch.setattr(cchs, "_search_by_name_detailed", stub)
    out = cchs.chain("Burke", "", state="NC")
    assert out["status"] == "no_owner_name"
    assert called == []  # build_chain() never searches when there's no parseable owner


def test_zero_records_found_is_not_found(monkeypatch):
    async def stub(state, county, name, max_docs=80):
        return [], None

    monkeypatch.setattr(cchs, "_search_by_name_detailed", stub)
    out = cchs.chain("Burke", "NOBODY HERE", state="NC")
    assert out["status"] == "not_found"
    assert out["platform"] == "cchs"


def test_deed_into_owner_found_is_ok_with_prior_instrument(monkeypatch):
    """SMITH JOHN took title from JONES MARY (2024 deed); JONES MARY took title from an
    earlier grantor in 2015 -- the chain should walk back one link (depth=3 allows it)."""
    async def stub(state, county, name, max_docs=80):
        last = (name or "").replace(",", "").split()[0] if name else ""
        if last == "SMITH":
            return [_doc("DEED", "2024-03-15", "1200", "450", "JONES MARY", "SMITH JOHN")], None
        if last == "JONES":
            return [_doc("DEED", "2015-06-01", "900", "100", "WILLIAMS OLD OWNER", "JONES MARY")], None
        return [], None

    monkeypatch.setattr(cchs, "_search_by_name_detailed", stub)
    out = cchs.chain("Burke", "SMITH JOHN", state="NC", depth=3)
    assert out["status"] == "ok"
    assert out["platform"] == "cchs"
    assert out["last_deed"]["book"] == "1200"
    assert out["last_deed"]["grantors"] == ["JONES MARY"]
    assert len(out["prior_instruments"]) == 1
    assert out["prior_instruments"][0]["book"] == "900"
    assert out["source_url"]  # search_url() resolved for a real cchs county


def test_gate_rejects_this_chain_without_description_or_deed_ref():
    """Confirms the new write-gate applies the same way to a cchs-sourced chain as to a
    nc_lookup-sourced one: with no binding computed (no gis.last_sale/county_deed_ref on the
    row) this must NOT be store-able just because the names matched exactly."""
    li = _Li(owner_name="SMITH JOHN")
    last_deed = {"grantor": "JONES MARY", "grantors": ["JONES MARY"], "grantee": "SMITH JOHN"}
    store, reason = gate_chain_binding(None, li, last_deed)
    assert store is False
    assert reason == "name_only"


def test_gate_accepts_when_description_corroborates():
    li = _Li(owner_name="SMITH JOHN", legal_description="LOT 14 PINE RIDGE SUB")
    last_deed = {"grantor": "JONES MARY", "grantee": "SMITH JOHN", "description": "LOT 14 PINE RIDGE SUB"}
    store, reason = gate_chain_binding({"status": "name_only"}, li, last_deed)
    assert store is True
    assert reason == "strict_name_and_description"


def test_search_by_name_still_swallows_a_wall_to_empty_for_every_OTHER_caller(monkeypatch):
    """search_by_name()'s own public contract is deliberately unchanged (enrichment_cchs_rod.py,
    rod/enrich.py's generic dispatch, and this module's own __main__ block all call it directly
    and expect a plain list, never an exception or a tuple) -- it still swallows a CchsWall to []
    exactly like every other failure. Only chain() (via _search_by_name_detailed(), tested
    below) gets the distinction. Mocks CchsWall being raised from inside the real fetch path,
    not the network itself."""
    async def raises_wall(host, url, xhr, what):
        raise cchs.CchsWall(f"{host} {what}: HTTP 403")

    monkeypatch.setattr(cchs, "_get_search_text", raises_wall)
    import asyncio as _asyncio
    docs = _asyncio.run(cchs.search_by_name("NC", "Burke", "ANYBODY"))
    assert docs == []


def test_chain_reports_walled_status_distinctly_from_not_found(monkeypatch):
    """Phase E item 5 (owner directive 2026-12-23): chain() must tell a wall apart from a
    genuine zero-record search. Fixed by routing chain()'s search() through
    _search_by_name_detailed() instead of the public search_by_name()."""
    async def stub(state, county, name, max_docs=80):
        return [], "us5.courthousecomputersystems.com search_by_name county=Cleveland: HTTP 403"

    monkeypatch.setattr(cchs, "_search_by_name_detailed", stub)
    out = cchs.chain("Cleveland", "ANYBODY", state="NC")
    assert out["status"] == "walled"


class _NoopClient:
    """Stand-in for http_client.client(): _search_by_name_detailed() primes cookies/session
    state with a few plain client().get() calls BEFORE it ever reaches _get_search_text() --
    monkeypatching _get_search_text() alone leaves those real network calls live (caught once,
    the hard way: the autouse live-socket-blocking fixture in conftest.py turned what used to be
    a silent real request into a loud ConnectError here, 2026-12-22). This stub makes the priming
    loop a no-op so the test actually exercises only what it claims to."""
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **k):
        return None


def test_search_by_name_detailed_surfaces_the_wall_reason_cchswall_carried(monkeypatch):
    async def raises_wall(host, url, xhr, what):
        raise cchs.CchsWall(f"{host} {what}: HTTP 403")

    monkeypatch.setattr(cchs, "_get_search_text", raises_wall)
    monkeypatch.setattr(cchs, "client", lambda *a, **k: _NoopClient())
    import asyncio as _asyncio
    docs, walled = _asyncio.run(cchs._search_by_name_detailed("NC", "Burke", "ANYBODY"))
    assert docs == []
    assert walled is not None and "403" in walled


def test_search_by_name_detailed_leaves_walled_none_on_a_genuine_other_failure(monkeypatch):
    """A network blip, a parse miss, or any non-wall exception must still come back as
    ([], None) -- only a CchsWall sets the second element, so chain() doesn't mistake an
    ordinary transient failure for a wall worth stopping a loop over."""
    async def raises_timeout(host, url, xhr, what):
        raise TimeoutError("boom")

    monkeypatch.setattr(cchs, "_get_search_text", raises_timeout)
    monkeypatch.setattr(cchs, "client", lambda *a, **k: _NoopClient())
    import asyncio as _asyncio
    docs, walled = _asyncio.run(cchs._search_by_name_detailed("NC", "Burke", "ANYBODY"))
    assert docs == []
    assert walled is None
