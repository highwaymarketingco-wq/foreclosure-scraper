"""Pure-logic tests for scripts/backfill_rod_lien_priority.py's candidate-scan gate
(_has_rod/_candidates) and the truncation-vs-stamped distinction in main()'s per-row loop --
the exact blind spot (HANDOFF item 144) this script was built to avoid: a too-broad ROD query
must be skipped as NOT SEARCHED, never silently written as "zero liens found"."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_rod_lien_priority as mod  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


def test_has_rod_true_when_rod_flag_set():
    assert mod._has_rod({"rod": {"found": True}}) is True


def test_has_rod_true_when_liens_present():
    assert mod._has_rod({"liens": [{"amount": 1}]}) is True


def test_has_rod_false_when_neither_present():
    assert mod._has_rod({}) is False


def _rec(state="SC", county="Pickens", raw=None, **extra):
    row = {"state": state, "county": county, "raw": raw if raw is not None else {"rod": {"found": True}},
           "source": "x", "source_url": "u", "listing_type": "foreclosure_sale",
           "defendant": "JOHN SMITH"}
    row.update(extra)
    return row


def test_candidates_excludes_rows_outside_target_states_and_counties(monkeypatch):
    rows = [
        _rec(state="NC", county="Pickens"),    # wrong state: NC has no entry in TARGETS
        _rec(state="SC", county="Greenville"),  # wrong county: not one of the 3 targets
        _rec(state="SC", county="Pickens"),     # eligible
    ]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod._candidates(Path("/unused"))
    assert len(out[("SC", "Pickens")]) == 1
    assert out[("SC", "Horry")] == []


def test_candidates_excludes_rows_without_rod_gate(monkeypatch):
    rows = [_rec(raw={})]  # no rod, no liens -- fails has_rod gate
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod._candidates(Path("/unused"))
    assert out[("SC", "Pickens")] == []


def test_candidates_never_reclobbers_an_existing_lien_priority(monkeypatch):
    rows = [_rec(raw={"rod": {"found": True}, "lien_priority": {"foreclosing_position": 1}})]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod._candidates(Path("/unused"))
    assert out[("SC", "Pickens")] == []  # already has it: never a candidate again


def test_candidates_tolerates_a_county_suffix(monkeypatch):
    rows = [_rec(county="Pickens County")]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod._candidates(Path("/unused"))
    assert len(out[("SC", "Pickens")]) == 1


class _RawDocs(list):
    """Stand-in for sc_chain's search result: an iterable of docs that also carries the
    `truncated` flag run_search_status() exposes and vendor.search_by_name() throws away --
    the whole reason this script calls the vendor's searcher directly instead."""

    def __init__(self, items=(), truncated=False):
        super().__init__(items)
        self.truncated = truncated


class _FakeVendor:
    """Minimal stand-in for rod/acclaim_names.py or rod/sc_lookup.py: make_searcher() returns
    a callable that hands back pre-canned responses in call order, one per real lookup
    attempted (no_owner/noname rows never reach the searcher at all)."""

    def __init__(self, responses):
        self._responses = list(responses)

    def make_searcher(self, state, county, session=None):
        def searcher(query, mode, extra):
            return self._responses.pop(0)
        return searcher


def _candidate_row(key, name, county="TestCounty"):
    li = Listing.model_construct(
        state="SC", county=county, defendant=name, source="x", source_url=key,
        listing_type=ListingType.FORECLOSURE_SALE, raw={"rod": {"found": True}})
    return key, li


def test_main_counts_truncated_separately_from_stamped_and_no_owner(monkeypatch, capsys):
    target = ("SC", "TestCounty")
    cands = [
        _candidate_row("k_trunc", "JOHN TRUNCATED SMITH"),
        _candidate_row("k_stamp", "JANE STAMPED DOE"),
        _candidate_row("k_noowner", ""),  # empty defendant: _owner_name() finds nothing
    ]
    fake_vendor = _FakeVendor([
        _RawDocs([], truncated=True),   # for k_trunc: too-broad query, NOT a real zero-liens result
        _RawDocs([], truncated=False),  # for k_stamp: genuine search, writes lien_priority
    ])
    monkeypatch.setattr(mod, "TARGETS", {target: fake_vendor})
    monkeypatch.setattr(mod, "_candidates", lambda docs_dir: {target: cands})
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "rows_eligible=3" in out
    assert "'stamped': 1" in out
    assert "'truncated': 1" in out
    assert "'no_owner': 1" in out
    assert "patches staged: 1" in out  # only the genuinely-searched row gets a patch
    assert "DRY RUN -- nothing written." in out


def test_main_writes_patches_nested_under_raw_with_lien_priority_and_rod_docs(monkeypatch):
    from contextlib import contextmanager

    target = ("SC", "TestCounty")
    cands = [_candidate_row("k_stamp", "JANE STAMPED DOE")]
    fake_vendor = _FakeVendor([_RawDocs([], truncated=False)])
    monkeypatch.setattr(mod, "TARGETS", {target: fake_vendor})
    monkeypatch.setattr(mod, "_candidates", lambda docs_dir: {target: cands})
    monkeypatch.setattr(mod, "board_patch_size_state", lambda docs_dir: {"ok": True})

    captured = {}

    @contextmanager
    def fake_lock(*a, **kw):
        yield

    def fake_patch(patches, summary, docs_dir=None):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "board_lock", fake_lock)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(sys, "argv", ["prog"])  # real run, not dry-run

    assert mod.main() == 0
    patch = captured["patches"]["k_stamp"]
    # 2026-12-22: must be nested under "raw" -- patch_existing_rows() merges a patch's "raw"
    # sub-key into the row's raw dict; a bare top-level key lands as a bogus record field
    # instead, never visible to raw.get("lien_priority") on reread.
    assert set(patch) == {"raw"}
    assert "lien_priority" in patch["raw"]
    assert "rod_docs" in patch["raw"]


def test_main_counties_flag_scopes_to_a_subset(monkeypatch, capsys):
    pickens = ("SC", "Pickens")
    horry = ("SC", "Horry")
    monkeypatch.setattr(mod, "TARGETS", {pickens: _FakeVendor([]), horry: _FakeVendor([])})
    monkeypatch.setattr(mod, "_candidates", lambda docs_dir: {pickens: [], horry: []})
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run", "--counties", "SC:Pickens"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "scanning board once for 1 counties..." in out
    assert "Horry" not in out
