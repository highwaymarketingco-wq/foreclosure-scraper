"""scripts/backfill_deed_index.py: dry run by default, one wall stops one host,
and the board is only loaded and written when it can change.

Nothing here touches the real board, the real sidecar or the network. The board
functions the script imports are replaced with recorders that FAIL the test when a
path that must not use them does; the sweep is replaced with a fake.
"""
from __future__ import annotations

import contextlib
import gzip
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_deed_index as bd  # noqa: E402

from foreclosure_scraper import deed_index  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows as REAL_ITER_BOARD_ROWS  # noqa: E402
from foreclosure_scraper.deed_index import DeedInstrument, Party  # noqa: E402
from foreclosure_scraper.enrichment_repeat_tax_loss import enrich_repeat_tax_loss  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.rod import cchs  # noqa: E402
from foreclosure_scraper.rod import inst_class as ic  # noqa: E402


class Guards:
    """Records calls to the functions a dry run must never reach."""

    def __init__(self):
        self.calls: list[str] = []
        self.sweeps: list[str] = []
        self.written: list[tuple] = []


@pytest.fixture
def forbidden(monkeypatch):
    """Every board and network entry point raises. Tests that may use one re-patch it.

    2026-12-14: join_board() was rewritten to stream (iter_board_rows + patch_existing_
    rows) instead of load_board()/write_artifact() -- those two names no longer exist on
    the module at all, so guarding them here would fail at fixture setup (monkeypatch.
    setattr raises AttributeError on a name the target doesn't have)."""
    g = Guards()

    def boom(name):
        def f(*a, **k):
            g.calls.append(name)
            raise AssertionError(f"{name} must not be called here")
        return f

    async def no_sweep(*a, **k):
        g.calls.append("sweep_loss_instruments")
        raise AssertionError("sweep_loss_instruments must not be called here")

    monkeypatch.setattr(bd, "board_lock", boom("board_lock"))
    monkeypatch.setattr(bd, "patch_existing_rows", boom("patch_existing_rows"))
    monkeypatch.setattr(bd, "iter_board_rows", boom("iter_board_rows"))
    monkeypatch.setattr(cchs, "sweep_loss_instruments", no_sweep)
    return g


def _instrument(names=("DOE JOHN Q",), county="Burke", page="101", parcel="9-1000001",
                date="2024-05-01") -> DeedInstrument:
    parties = [Party("PLACEHOLDER TRUSTEE SERVICES PLLC", kind="F")] + [Party(n, kind="I") for n in names]
    kind, losers = deed_index.derive_loss(ic.TRUSTEE_DEED, parties, "8123/456")
    return DeedInstrument(
        county=county, state="NC", source="cchs_classic", inst_code="TR/D", inst_class=ic.TRUSTEE_DEED,
        recorded_date=date, book="9001", page=page, instrument_no=f"2024{page}", parcel_id=parcel,
        grantors=[p.name for p in parties], grantor_parties=parties, grantees=["EXAMPLE MORTGAGE HOLDINGS LLC"],
        description="8123/456", loss_kind=kind, loser_names=losers)


def _result(county, instruments=(), walled=None, problems=()):
    return cchs.SweepResult("NC", county, instruments=list(instruments), kinds=("TR/D", "COM/D", "SHF/D"),
                            kinds_source="dictionary", requests=5, windows=1 if instruments else 0,
                            rows=len(instruments) * 3, walled=walled, problems=list(problems))


def _fake_sweeper(monkeypatch, per_county: dict, guards: Guards):
    async def fake(state, county, start, end):
        guards.sweeps.append(county)
        return per_county.get(county) or _result(county)

    monkeypatch.setattr(cchs, "sweep_loss_instruments", fake)


def _write_board(docs: Path, rows: list[dict]) -> None:
    docs.mkdir(parents=True, exist_ok=True)
    with gzip.open(docs / "listings.json.gz", "wt", encoding="utf-8") as f:
        json.dump(rows, f)


def _listing(owner, county="Burke", state="NC", parcel="P2", raw=None) -> Listing:
    return Listing(source="s", source_url=f"https://example.com/{owner}-{parcel}",
                   listing_type=ListingType.TAX_LIEN, state=state, county=county,
                   owner_name=owner, parcel_id=parcel, raw=raw or {})


def _board_row(owner, county="Burke", state="NC", parcel="P2", raw=None) -> dict:
    """The same identity a _listing() carries, as the raw dict iter_board_rows yields."""
    return {"source": "s", "source_url": f"https://example.com/{owner}-{parcel}",
            "state": state, "county": county, "owner_name": owner, "parcel_id": parcel,
            "street_address": None, "zip_code": None, "case_number": None,
            "raw": raw if raw is not None else {}}


def _args(tmp_path, *extra):
    return ["--db", str(tmp_path / "d.db"), "--docs", str(tmp_path / "docs"), *extra]


# --- dry run -------------------------------------------------------------------------
def test_default_is_a_dry_run_that_touches_no_network_no_board_and_writes_nothing(
        forbidden, tmp_path, capsys):
    assert bd.main(_args(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "Burke" in out and "Lincoln" in out and "not built yet" in out
    assert forbidden.calls == []
    assert not (tmp_path / "d.db").exists() and not (tmp_path / "docs").exists()


def test_dry_run_prints_the_plan_per_host(forbidden, tmp_path, capsys):
    bd.main(_args(tmp_path, "--from-year", "2024", "--to-year", "2025"))
    out = capsys.readouterr().out
    assert re.search(r"Burke\s+host us5\s+~7 requests", out)     # 3 bootstrap + 2 per year x 2 years
    assert re.search(r"Lincoln\s+host us4", out)
    assert "hosts touched: us4, us5" in out


def test_dry_run_shows_sidecar_coverage_without_modifying_the_file(forbidden, tmp_path, capsys):
    con = deed_index.connect(tmp_path / "d.db")
    deed_index.upsert(con, [_instrument()])
    con.close()
    before = (tmp_path / "d.db").read_bytes()
    bd.main(_args(tmp_path))
    out = capsys.readouterr().out
    assert "1 instruments" in out and "Burke" in out and "1 name a loser" in out
    assert (tmp_path / "d.db").read_bytes() == before
    assert forbidden.calls == []


def test_preview_board_streams_the_board_and_never_loads_it(forbidden, tmp_path, monkeypatch, capsys):
    """--preview-board is the only board contact a dry run has, and it is board_stream."""
    con = deed_index.connect(tmp_path / "d.db")
    deed_index.upsert(con, [_instrument()])
    con.close()
    _write_board(tmp_path / "docs", [
        {"owner_name": "DOE JOHN Q", "county": "Burke", "state": "NC"},
        {"owner_name": "SOMEONE ELSE", "county": "Burke", "state": "NC"}])
    monkeypatch.setattr(bd, "iter_board_rows", REAL_ITER_BOARD_ROWS)
    assert bd.main(_args(tmp_path, "--preview-board")) == 0
    assert "'candidate_rows': 1" in capsys.readouterr().out
    assert forbidden.calls == []                          # load_board / board_lock / write_artifact untouched


def test_apply_and_sweep_only_cannot_be_combined(forbidden, tmp_path):
    with pytest.raises(SystemExit):
        bd.main(_args(tmp_path, "--apply", "--sweep-only"))


# --- sweep only -------------------------------------------------------------------------
def test_sweep_only_fills_the_sidecar_and_never_opens_the_board(forbidden, tmp_path, monkeypatch, capsys):
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", [_instrument(), _instrument(page="102")])}, forbidden)
    assert bd.main(_args(tmp_path, "--sweep-only")) == 0
    out = capsys.readouterr().out
    assert "2 instruments" in out and "board not touched" in out
    assert forbidden.sweeps == ["Burke", "Cleveland", "Henderson", "Lincoln"]
    assert [r["page"] for r in deed_index.load_loss_rows(tmp_path / "d.db")] == ["101", "102"]
    assert "load_board" not in forbidden.calls and "iter_board_rows" not in forbidden.calls


def test_one_wall_stops_that_host_skips_its_other_counties_and_exits_2(forbidden, tmp_path, monkeypatch, capsys):
    """Burke and Cleveland share us5; Henderson and Lincoln share us4."""
    _fake_sweeper(monkeypatch, {
        "Burke": _result("Burke", walled="us5.courthousecomputersystems.com search 2010-01-01..2010-12-31: HTTP 403"),
        "Henderson": _result("Henderson", walled="us4.courthousecomputersystems.com search 2010-01-01..2010-12-31: HTTP 403"),
    }, forbidden)
    assert bd.main(_args(tmp_path, "--sweep-only")) == 2
    out = capsys.readouterr().out
    assert forbidden.sweeps == ["Burke", "Henderson"]        # Cleveland and Lincoln never asked
    assert "WALL" in out and "not retried" in out
    assert "Cleveland" in out and "host us5 already walled" in out
    assert "Lincoln" in out and "host us4 already walled" in out


def test_a_shape_problem_or_a_capped_window_also_exits_2(forbidden, tmp_path, monkeypatch, capsys):
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", [_instrument()],
                                                 problems=["2024-01-01..2024-12-31: search reply has no <recordcount>"])},
                  forbidden)
    assert bd.main(_args(tmp_path, "--sweep-only", "--counties", "Burke")) == 2
    assert "PROBLEM: 2024-01-01..2024-12-31" in capsys.readouterr().out


def test_a_county_on_another_platform_is_skipped_not_swept(forbidden, tmp_path, monkeypatch, capsys):
    _fake_sweeper(monkeypatch, {}, forbidden)
    assert bd.main(_args(tmp_path, "--sweep-only", "--counties", "Buncombe,Burke")) == 0
    assert forbidden.sweeps == ["Burke"]
    assert "Buncombe" in capsys.readouterr().out


def test_the_sweep_refreshes_losers_so_a_standing_officer_is_dropped(forbidden, tmp_path, monkeypatch, capsys):
    docs = []
    for n in range(1, 21):
        parties = [Party("ROE RICHARD T", kind="I"), Party(f"TAXPAYER{n:02d} PERSON", kind="I")]
        kind, losers = deed_index.derive_loss(ic.COMMISSIONER_DEED, parties, "TAX FORECLOSURE")
        docs.append(DeedInstrument(
            county="Burke", state="NC", source="cchs_classic", inst_code="COM/D",
            inst_class=ic.COMMISSIONER_DEED, recorded_date="2024-01-01", book="9001", page=str(n),
            instrument_no=f"2024{n:05d}", grantors=[p.name for p in parties], grantor_parties=parties,
            description="TAX FORECLOSURE", loss_kind=kind, loser_names=losers))
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", docs)}, forbidden)
    bd.main(_args(tmp_path, "--sweep-only", "--counties", "Burke"))
    assert "Burke, NC" in capsys.readouterr().out
    assert all("ROE RICHARD T" not in r["loser_names"] for r in deed_index.load_loss_rows(tmp_path / "d.db"))


# --- apply -------------------------------------------------------------------------------
# 2026-12-14: join_board() was rewritten to stream the board instead of load_board()-ing
# it whole (same OOM risk as the rest of the script family). A faked "board" is now a real
# temp listings.json.gz (via _write_board/_board_row) that iter_board_rows reads twice
# (pass 1 builds the loser index, pass 2 matches); patch_existing_rows is the recorder
# instead of write_artifact, and there is no load_board at all to stub a return value for.
def _allow_board(monkeypatch, guards: Guards):
    """apply's board path: the real iter_board_rows against whatever _write_board wrote."""
    monkeypatch.setattr(bd, "iter_board_rows", REAL_ITER_BOARD_ROWS)
    monkeypatch.setattr(bd, "board_lock", lambda *a, **k: contextlib.nullcontext())

    def fake_patch(patches, summary, docs_dir=None):
        guards.written.append((patches, summary, docs_dir))
        return {"applied": len(patches)}

    monkeypatch.setattr(bd, "patch_existing_rows", fake_patch)


def test_apply_sweeps_previews_then_joins_and_writes_once(forbidden, tmp_path, monkeypatch, capsys):
    _write_board(tmp_path / "docs", [_board_row("DOE JOHN Q", parcel="P2"),
                                     _board_row("SOMEONE ELSE", parcel="P3")])
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", [_instrument()])}, forbidden)
    _allow_board(monkeypatch, forbidden)
    assert bd.main(_args(tmp_path, "--apply")) == 0
    out = capsys.readouterr().out
    assert "'candidate_rows': 1" in out and "'tagged_rows': 1" in out and "'written': True" in out
    (patches, summary, docs_dir), = forbidden.written
    assert len(patches) == 1
    patch = next(iter(patches.values()))
    assert patch["raw"]["repeat_tax_loss"]["prior_losses"] == 1
    assert patch["raw"]["deed_index"][0]["book"] == "9001"
    assert summary == {"backfill_deed_index": 1}
    assert forbidden.sweeps == ["Burke", "Cleveland", "Henderson", "Lincoln"]


def test_apply_never_loads_the_board_when_no_owner_can_match(forbidden, tmp_path, monkeypatch, capsys):
    _write_board(tmp_path / "docs", [_board_row("SOMEONE ELSE")])
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", [_instrument()])}, forbidden)
    _allow_board(monkeypatch, forbidden)
    assert bd.main(_args(tmp_path, "--apply")) == 0
    assert "board not loaded, nothing written" in capsys.readouterr().out
    assert forbidden.written == []


def test_apply_never_touches_the_board_when_the_sweep_found_nothing(forbidden, tmp_path, monkeypatch, capsys):
    """Both hosts walled: an empty sidecar. Exit 2, and not even the stream is opened
    (iter_board_rows stays guarded by `forbidden` -- never un-guarded in this test)."""
    _fake_sweeper(monkeypatch, {
        "Burke": _result("Burke", walled="us5 HTTP 403"),
        "Henderson": _result("Henderson", walled="us4 HTTP 403")}, forbidden)
    assert bd.main(_args(tmp_path, "--apply")) == 2
    assert "nothing to join: board not touched" in capsys.readouterr().out
    assert forbidden.calls == []


def test_apply_does_not_republish_the_board_when_the_guard_excludes_every_match(
        forbidden, tmp_path, monkeypatch, capsys):
    """The stream preview counts the name; the self-match guard then finds it is the
    parcel he lost (vendor key 9-1000001 is board key 91000001). Nothing changed, so
    the board is streamed (both passes) but nothing is patched."""
    _write_board(tmp_path / "docs", [_board_row("DOE JOHN Q", parcel="91000001")])
    _fake_sweeper(monkeypatch, {"Burke": _result("Burke", [_instrument(parcel="9-1000001")])}, forbidden)
    _allow_board(monkeypatch, forbidden)
    assert bd.main(_args(tmp_path, "--apply")) == 0
    assert "'written': False" in capsys.readouterr().out
    assert forbidden.written == []


def test_apply_no_sweep_joins_from_the_sidecar_as_it_is(forbidden, tmp_path, monkeypatch, capsys):
    con = deed_index.connect(tmp_path / "d.db")
    deed_index.upsert(con, [_instrument()])
    con.close()
    _write_board(tmp_path / "docs", [_board_row("DOE JOHN Q")])
    _allow_board(monkeypatch, forbidden)
    assert bd.main(_args(tmp_path, "--apply", "--no-sweep")) == 0
    assert forbidden.sweeps == [] and len(forbidden.written) == 1


def test_the_board_lock_wraps_only_the_patch_call(forbidden, tmp_path, monkeypatch):
    """Deliberate scope change from the pre-streaming version, consistent with every
    other fix in this script family today: the lock now wraps only the actual write
    (patch_existing_rows), not the whole compute-then-write span -- the two streaming
    passes that decide WHAT to patch need no exclusive access to the board file."""
    events = []

    @contextlib.contextmanager
    def lock(*a, **k):
        events.append(("lock", k.get("owner")))
        yield
        events.append("unlock")

    con = deed_index.connect(tmp_path / "d.db")
    deed_index.upsert(con, [_instrument()])
    con.close()
    _write_board(tmp_path / "docs", [_board_row("DOE JOHN Q")])
    monkeypatch.setattr(bd, "iter_board_rows", REAL_ITER_BOARD_ROWS)
    monkeypatch.setattr(bd, "board_lock", lock)
    monkeypatch.setattr(bd, "patch_existing_rows",
                        lambda *a, **k: (events.append("patch"), {"applied": 1})[1])
    bd.main(_args(tmp_path, "--apply", "--no-sweep"))
    assert events == [("lock", "backfill_deed_index"), "patch", "unlock"]


# --- differential: the streamed join_board must verdict identically to the unchanged,
# in-memory enrich_repeat_tax_loss() on the same scenarios ------------------------------
def _mk(owner_name, county="Buncombe", state="NC", parcel_id=None, deed_chain=None, source="s"):
    return Listing(source=source, source_url=f"https://example.com/{owner_name}-{parcel_id}",
                   listing_type=ListingType.TAX_LIEN, state=state, county=county,
                   owner_name=owner_name, parcel_id=parcel_id,
                   raw={"deed_chain": deed_chain} if deed_chain else {})


def _dc(grantor, doc_type, date="2020-01-01"):
    return {"summary": {"prior_owner": grantor, "distress_transfers": [
        {"date": date, "doc_type": doc_type, "grantor": grantor, "price": None, "source": "rod"}]}}


def _chain(entries, prior_owner=None):
    return {"summary": {"prior_owner": prior_owner, "distress_transfers": entries}}


def _entry(doc_type, grantors=None, grantor=None, date="2022-03-01"):
    e = {"date": date, "doc_type": doc_type, "price": None, "source": "rod_docs"}
    if grantors is not None:
        e["grantors"] = grantors
    if grantor is not None:
        e["grantor"] = grantor
    return e


def _sidecar_row(names, county="Burke", state="NC", date="2024-05-01", book="9001", page="101",
                 parcel="9-1000001", code="TR/D", cls=ic.TRUSTEE_DEED):
    return {"county": county, "state": state, "recorded_date": date, "book": book, "page": page,
            "parcel_id": parcel, "inst_code": code, "inst_class": cls, "loser_names": names,
            "doc_key": f"{county}|{state}|{book}|{page}||{code}"}


def test_streamed_join_board_matches_the_library_function_on_every_scenario(tmp_path, monkeypatch):
    """join_board() reimplements enrich_repeat_tax_loss()'s two passes around streaming
    instead of calling it (its Iterable[Listing] signature can't be made streaming-safe
    without a materialized list -- see join_board's own docstring). This is the proof
    that the reimplementation verdicts identically: build the same scenarios as both
    Listing objects (fed to the untouched library function) and raw dicts (fed to
    join_board via a real temp board file), and compare the full tagged content --
    not just a tagged/not-tagged boolean -- row for row."""
    scenarios = [
        # basic cross-parcel match: SMITH JOHN lost P1 (own deed_chain), now holds P2.
        ("SMITH JOHN", "Buncombe", "NC", "P1", _dc("SMITH JOHN", "TAX DEED")),
        ("SMITH JOHN", "Buncombe", "NC", "P2", None),
        # self-match guard: DOE JANE's own chain shows HER OWN parcel's prior loss.
        ("DOE JANE", "Buncombe", "NC", "P3", _dc("DOE JANE", "SHERIFF'S DEED")),
        # unrelated owner, no match at all.
        ("SOMEONE ELSE", "Buncombe", "NC", "P4", None),
        # different county: SMITH JOHN in a different county never matches P1's loss.
        ("SMITH JOHN", "Henderson", "NC", "P5", None),
        # entity owner never matches even with its own loss-shaped deed_chain.
        ("ABC HOLDINGS LLC", "Buncombe", "NC", "P6", _dc("ABC HOLDINGS LLC", "TAX DEED")),
        ("ABC HOLDINGS LLC", "Buncombe", "NC", "P7", None),
        # two losses on the SAME current owner, newest first.
        ("ROE RICHARD", "Burke", "NC", "P8",
         _chain([_entry("TAX DEED", grantors=["ROE RICHARD"], date="2018-01-01")])),
        ("ROE RICHARD", "Burke", "NC", "P9",
         _chain([_entry("SHERIFF'S DEED", grantors=["ROE RICHARD"], date="2022-06-01")])),
        ("ROE RICHARD", "Burke", "NC", "P10", None),
        # sidecar-only match (loss never on the board at all) + a wrong-state near-miss.
        ("DOE JANE Q", "Henderson", "NC", "P11", None),
        ("DOE JANE Q", "Henderson", "SC", "P12", None),
    ]
    sidecar = [_sidecar_row(["DOE JANE Q"], county="Henderson", state="NC", parcel="9-2000002")]

    # Independent, hand-verified expectation (so agreement isn't just two implementations
    # sharing the same bug): P2 matches P1's loss; P8 and P9 each have their OWN loss
    # excluded by the self-match guard but match the OTHER's (the guard is per-loss, not
    # per-owner -- confirmed by tracing _same_property against the real P8/P9 data, and
    # consistent with the library's own test_most_recent_loss_picked_when_multiple, where
    # neither "lost" row is a clean bystander either); P10 has no loss of its own to
    # exclude, so it matches BOTH P8's and P9's; P11 matches the sidecar. Every other row
    # is untagged (self-match guard excludes its only candidate, wrong county/state,
    # entity, or simply unrelated).
    expect_tagged = {"P2": True, "P8": True, "P9": True, "P10": True, "P11": True}
    expect_prior_losses = {"P10": 2}           # the only row matching more than one loss

    # -- old: the unchanged library function on real Listing objects.
    listings = [_mk(owner, county=county, state=state, parcel_id=parcel, deed_chain=dc)
                for owner, county, state, parcel, dc in scenarios]
    enrich_repeat_tax_loss(listings, deed_index_rows=sidecar)
    old_by_parcel = {li.parcel_id: dict(li.raw or {}) for li in listings}

    # -- new: the same scenarios as a real streamed board file, patches captured directly.
    def _raw_for(dc):
        return {"deed_chain": dc} if dc else {}

    _write_board(tmp_path / "docs", [
        _board_row(owner, county=county, state=state, parcel=parcel, raw=_raw_for(dc))
        for owner, county, state, parcel, dc in scenarios])
    monkeypatch.setattr(bd, "board_lock", lambda *a, **k: contextlib.nullcontext())
    captured = {}
    monkeypatch.setattr(bd, "patch_existing_rows",
                        lambda patches, summary, docs_dir=None: captured.update(patches=patches) or
                        {"applied": len(patches)})
    stats = bd.join_board(tmp_path / "docs", sidecar)
    new_by_key = captured.get("patches", {})
    new_by_parcel = {}
    for key, patch in new_by_key.items():
        # keys are dedupe_key()s, not parcel_ids -- recover the parcel each patch applies
        # to by matching it back against the scenario it was built from (every parcel_id
        # here is unique, so the parcel is identifiable from the key's own "parcel:" shape
        # or, failing that, by re-deriving each scenario's own dedupe_key for comparison).
        for owner, county, state, parcel, dc in scenarios:
            li = Listing.model_construct(state=state, county=county, parcel_id=parcel,
                                         street_address=None, zip_code=None, case_number=None,
                                         source_url=f"https://example.com/{owner}-{parcel}")
            if li.dedupe_key() == key:
                new_by_parcel[parcel] = patch["raw"]
                break

    for _, _, _, parcel, _ in scenarios:
        old_tag = old_by_parcel[parcel].get("repeat_tax_loss")
        new_tag = new_by_parcel.get(parcel, {}).get("repeat_tax_loss")
        assert bool(old_tag) == bool(new_tag) == expect_tagged.get(parcel, False), \
            f"tagged mismatch for {parcel}: old={bool(old_tag)} new={bool(new_tag)} " \
            f"expected={expect_tagged.get(parcel, False)}"
        if old_tag:
            assert old_tag["prior_losses"] == expect_prior_losses.get(parcel, 1), \
                f"prior_losses mismatch for {parcel}: library gave {old_tag['prior_losses']}"
            assert old_tag == new_tag, f"repeat_tax_loss content differs for {parcel}: {old_tag} != {new_tag}"
            assert old_by_parcel[parcel]["deed_index"] == new_by_parcel[parcel]["deed_index"], \
                f"deed_index content differs for {parcel}"

    assert stats["tagged_rows"] == len(new_by_key) == sum(expect_tagged.values())


def test_build_plan_estimates_requests_and_marks_other_platforms():
    plan = {p["county"]: p for p in bd.build_plan(["Burke", "Buncombe"], 2010, 2026)}
    assert plan["Burke"]["est_requests"] == 3 + 2 * 17 and plan["Burke"]["host"] == "us5"
    assert plan["Buncombe"]["host"] is None and plan["Buncombe"]["est_requests"] == 0
