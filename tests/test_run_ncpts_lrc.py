"""scripts/run_ncpts_lrc.py's board-I/O rewrite (2026-12-15): used to call load_board() (~2.8GB
for the whole board) to find and mutate the 14,695-of-913,536 rows that match its own filter
(NC, no coords, no raw['ncpts_lrc'] flag yet, carries raw['nc_ptscloud_delinquent_tax'] with
tenant+parcel).

Covers:
  1. _is_candidate() matches exactly the rows the script means to target and excludes
     everything else (wrong state, already has coords, already tried, missing tenant/parcel).
  2. _diff_dump() catches an arbitrary field change with no enumeration (same design as
     resolve_anderson_from_roll.py's).
  3. main() end-to-end: only real candidates are collected; a resolved lead's patch lands
     (field-agnostic, including a raw sub-key); identity is captured BEFORE enrich_one() runs
     (the identity-capture hazard this script shares with resolver_backfill_parcel.py: a
     target with neither parcel_id nor street_address, resolved to a parcel for the first
     time, must still patch the row its PRE-resolution dedupe_key() names); a dedupe_key()
     collision skips patching both candidates; everything excluded by _is_candidate() is left
     completely untouched.
  4. Checkpointing: patch_existing_rows() fires more than once across multiple batches, not
     just once at the end.
  5. --dry-run never locks or writes; --limit caps the target count.

search_by_parcel()/get_parcel_detail() (the network boundary) are replaced with small fakes;
enrich_one() itself runs for real against their fake responses, so its own field-filling
rules are exercised, not just the fact that something was called.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import run_ncpts_lrc as ncpts  # noqa: E402

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


def _row(i: int, **kw) -> Listing:
    base = dict(source="src.seed", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.TAX_LIEN, state="NC", county="Onslow",
                street_address=None, parcel_id=None, owner_name=None, raw={})
    base.update(kw)
    return Listing(**base)


async def _fake_search_by_parcel(client, tenant, parcel_num):
    if parcel_num == "NOMATCH":
        return []
    return [{"id": f"rec-{parcel_num}", "propertyAddress1": f"{parcel_num} Resolved Way",
              "propertyAddress2": "Jacksonville"}]


async def _fake_get_parcel_detail(client, tenant, parcel_id):
    return {
        "formattedPin": parcel_id.removeprefix("rec-"),
        "primaryOwnerName": "RESOLVED OWNER",
        "totalPropertyValue": "150000",
        "acreage": "0.5",
        "zoning": "R-1",
        "mailingAddress1": "PO Box 1",
        "landUse": "Residential",
    }


@pytest.fixture
def scratch_repo(tmp_path, monkeypatch):
    """Redirect the script's REPO/DOCS to an isolated tmp tree and replace the network
    boundary with fakes -- mirrors test_resolve_anderson_from_roll.py's scratch_repo fixture,
    plus the DOCS redirect ingest_new_county_sources.py's own fixture needed (run_ncpts_lrc.py
    computes DOCS as a module-level constant, not a local inside main())."""
    repo = tmp_path / "repo"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    monkeypatch.setattr(ncpts, "REPO", repo)
    monkeypatch.setattr(ncpts, "DOCS", docs)
    monkeypatch.setattr(ncpts, "search_by_parcel", _fake_search_by_parcel)
    monkeypatch.setattr(ncpts, "get_parcel_detail", _fake_get_parcel_detail)
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    return repo


def _seed_board(docs: Path) -> list[Listing]:
    rows = [
        _row(0, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "801-154"}}),
        _row(1, latitude=35.1, longitude=-77.4,
             raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "999-1"}}),  # has coords: skip
        _row(2, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "999-2"},
                     "ncpts_lrc": True}),  # already tried: skip
        _row(3, raw={}),  # no nc_ptscloud sidecar at all: skip
        _row(4, state="SC", raw={"nc_ptscloud_delinquent_tax": {"tenant": "X", "parcel": "999-3"}}),  # wrong state
        _row(5, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "NOMATCH"}}),  # target: no LRC match
        # A dedupe_key() collision: both lack parcel/street/zip/case_number, same source_url.
        _row(6, source_url="https://example.test/shared",
             raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "colA"}}),
        _row(7, source_url="https://example.test/shared",
             raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "colB"}}),
    ]
    wa.write_artifact(rows, {"notes": "run_ncpts_lrc integration seed"}, docs_dir=docs)
    return rows


def test_is_candidate_matches_exactly_the_right_rows():
    base_raw = {"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "801-154"}}
    assert ncpts._is_candidate({"state": "NC", "raw": base_raw}) == ("Onslow", "801-154")
    assert ncpts._is_candidate({"state": "SC", "raw": base_raw}) is None
    assert ncpts._is_candidate({"state": "NC", "latitude": 35.0, "longitude": -77.0, "raw": base_raw}) is None
    assert ncpts._is_candidate({"state": "NC", "raw": {**base_raw, "ncpts_lrc": True}}) is None
    assert ncpts._is_candidate({"state": "NC", "raw": {}}) is None
    assert ncpts._is_candidate({"state": "NC", "raw": {"nc_ptscloud_delinquent_tax": {"tenant": "Onslow"}}}) is None
    assert ncpts._is_candidate({"state": "NC", "raw": None}) is None


def test_diff_dump_catches_an_arbitrary_field_change_with_no_enumeration():
    before = {"zoning": None, "parcel_id": None, "raw": {"ncpts_lrc": None}}
    after = {"zoning": "R-1", "parcel_id": "801154", "raw": {"ncpts_lrc": True, "land_use": "Residential"}}
    patch = ncpts._diff_dump(before, after)
    assert patch == {"zoning": "R-1", "parcel_id": "801154",
                      "raw": {"ncpts_lrc": True, "land_use": "Residential"}}


def test_diff_dump_returns_none_when_nothing_changed():
    before = {"zoning": "R-1", "raw": {"ncpts_lrc": True}}
    after = {"zoning": "R-1", "raw": {"ncpts_lrc": True}}
    assert ncpts._diff_dump(before, after) is None


def test_main_resolves_targets_and_leaves_everything_else_alone(scratch_repo, monkeypatch, capsys):
    docs = scratch_repo / "docs"
    _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["run_ncpts_lrc.py"])

    rc = ncpts.main()
    assert rc == 0

    rows = {li.source_url: li for li in wa.load_board(docs)}

    # row 0: the real target -- resolved, identity preserved (dedupe_key() before mutation
    # used an address/case/url-less fallback; parcel_id was set by resolution).
    r0 = rows["https://example.test/u0"]
    assert r0.parcel_id == "801-154"
    assert r0.street_address == "801-154 Resolved Way"
    assert r0.owner_name == "RESOLVED OWNER"
    assert r0.assessed_value == 150000.0
    assert r0.acreage == 0.5
    assert r0.zoning == "R-1"
    assert r0.raw.get("ncpts_lrc") is True
    assert r0.raw.get("land_use") == "Residential"

    # excluded rows: completely untouched
    assert rows["https://example.test/u1"].raw == {
        "nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "999-1"}}
    assert rows["https://example.test/u2"].raw.get("ncpts_lrc") is True and "land_use" not in rows["https://example.test/u2"].raw
    assert rows["https://example.test/u3"].raw == {}
    assert rows["https://example.test/u4"].parcel_id is None

    # row 5: a real target with no LRC match -- tried, nothing to patch.
    assert rows["https://example.test/u5"].parcel_id is None
    assert rows["https://example.test/u5"].raw.get("ncpts_lrc") is not True

    # rows 6/7: dedupe_key() collision -- both skipped, neither patched, despite both being
    # otherwise-resolvable targets.
    assert rows["https://example.test/shared"] is not None  # at least one survives under the shared key
    both = [li for li in wa.load_board(docs) if li.source_url == "https://example.test/shared"]
    assert len(both) == 2
    assert all(li.parcel_id is None for li in both)


def test_identity_is_captured_before_enrich_one_mutates_parcel_id(scratch_repo, monkeypatch):
    """A target with neither parcel_id nor street_address keys off its (fallback) dedupe_key()
    branch before resolution. enrich_one() sets parcel_id for the first time, which would jump
    dedupe_key() to its (different) parcel branch if computed AFTER -- the patch must still
    land on the row the PRE-mutation key names."""
    docs = scratch_repo / "docs"
    row = _row(0, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": "801-154"}})
    pre_key = row.dedupe_key()
    assert "parcel" not in pre_key  # confirms the fallback branch, not the parcel branch
    wa.write_artifact([row], {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setattr(sys, "argv", ["run_ncpts_lrc.py"])

    assert ncpts.main() == 0

    patched = wa.load_board(docs)[0]
    assert patched.parcel_id == "801-154"
    assert patched.source_url == row.source_url  # same row, not a duplicate


def test_checkpointing_calls_patch_existing_rows_more_than_once(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    rows = [_row(i, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": f"p{i}"}})
            for i in range(6)]
    wa.write_artifact(rows, {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setattr(ncpts, "BATCH_SIZE", 2)
    monkeypatch.setattr(ncpts, "CHECKPOINT_EVERY_BATCHES", 1)
    calls = []
    real_patch = wa.patch_existing_rows

    def counting_patch(patches, summary, docs_dir=None):
        calls.append(len(patches))
        return real_patch(patches, summary, docs_dir=docs_dir)
    monkeypatch.setattr(ncpts, "patch_existing_rows", counting_patch)
    monkeypatch.setattr(sys, "argv", ["run_ncpts_lrc.py"])

    assert ncpts.main() == 0
    assert len(calls) >= 2  # checkpointed at least twice across 3 batches of 2


def test_dry_run_never_locks_or_writes(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    before = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["run_ncpts_lrc.py", "--dry-run"])

    assert ncpts.main() == 0

    after = wa.load_board(docs)
    assert len(after) == len(before)
    assert all(li.parcel_id is None for li in after if li.source_url == "https://example.test/u0")


def test_limit_caps_the_target_count(scratch_repo, monkeypatch, capsys):
    docs = scratch_repo / "docs"
    rows = [_row(i, raw={"nc_ptscloud_delinquent_tax": {"tenant": "Onslow", "parcel": f"p{i}"}})
            for i in range(10)]
    wa.write_artifact(rows, {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setattr(sys, "argv", ["run_ncpts_lrc.py", "--dry-run", "--limit", "3"])

    assert ncpts.main() == 0
    out = capsys.readouterr().out
    assert "--limit applied: 3" in out
