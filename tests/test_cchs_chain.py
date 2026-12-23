"""Tests for rod/cchs.py's chain() (owner directive 2026-12-23: Burke/Cleveland deed-chain
wrapper, code only -- no live request against the real site is made anywhere in this file or
in building chain() itself; every search_by_name() call here is monkeypatched to a stub that
returns hand-built RodDoc fixtures, never touching the network. The actual 10-row live trial is
reserved for Hermes."""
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
        return []

    monkeypatch.setattr(cchs, "search_by_name", stub)
    out = cchs.chain("Burke", "", state="NC")
    assert out["status"] == "no_owner_name"
    assert called == []  # build_chain() never searches when there's no parseable owner


def test_zero_records_found_is_not_found(monkeypatch):
    async def stub(state, county, name, max_docs=80):
        return []

    monkeypatch.setattr(cchs, "search_by_name", stub)
    out = cchs.chain("Burke", "NOBODY HERE", state="NC")
    assert out["status"] == "not_found"
    assert out["platform"] == "cchs"


def test_deed_into_owner_found_is_ok_with_prior_instrument(monkeypatch):
    """SMITH JOHN took title from JONES MARY (2024 deed); JONES MARY took title from an
    earlier grantor in 2015 -- the chain should walk back one link (depth=3 allows it)."""
    async def stub(state, county, name, max_docs=80):
        last = (name or "").replace(",", "").split()[0] if name else ""
        if last == "SMITH":
            return [_doc("DEED", "2024-03-15", "1200", "450", "JONES MARY", "SMITH JOHN")]
        if last == "JONES":
            return [_doc("DEED", "2015-06-01", "900", "100", "WILLIAMS OLD OWNER", "JONES MARY")]
        return []

    monkeypatch.setattr(cchs, "search_by_name", stub)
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


def test_search_by_name_internal_failure_surfaces_as_empty_not_a_crash(monkeypatch):
    """Documents the known limitation (see cchs.py's chain() docstring): search_by_name()
    swallows CchsWall and every other exception internally and returns [] -- chain() cannot
    distinguish a wall from a true zero-record search through this interface."""
    async def stub(state, county, name, max_docs=80):
        return []  # what search_by_name() actually returns on a CchsWall today

    monkeypatch.setattr(cchs, "search_by_name", stub)
    out = cchs.chain("Cleveland", "ANYBODY", state="NC")
    assert out["status"] == "not_found"  # NOT "walled" -- the gap is real, not a test bug
