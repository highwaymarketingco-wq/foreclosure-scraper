"""scripts/resolve_anderson_from_roll.py's board-I/O rewrite (2026-12-14): --apply used to call
load_board() (~3GB for the whole board) to find and mutate the roughly 190-250 of a ~1,500-
candidate population a real run actually resolves. The dry-run path (_dry_run, streamed via
board_stream.iter_board_rows()) was already safe and is unchanged; this file covers the --apply
rewrite only.

Covers:
  1. _is_candidate() matches exactly the rows the script means to target (address-less, parcel-
     less Anderson SC leads) and excludes everything else.
  2. _diff_dump() captures an ARBITRARY field that changed (not just the resolver's own hand-
     enumerated fields in the module docstring) -- the whole point of the model_dump()-diff
     design: it needs no enumeration to stay correct.
  3. main() end-to-end: only real candidates are collected and passed to the resolver; a
     resolved lead's patch lands (field-agnostic, including a raw["gis"] sub-key); an
     unresolved lead and every excluded row are left completely untouched; identity is
     captured BEFORE resolution (same hazard, same fix, as resolver_backfill_parcel.py).
  4. A dedupe_key() collision between two candidates skips patching both.
  5. dry-run (unchanged) never touches the board.

The resolver (enrichment_resolve_name_to_property.enrich_resolve_name_to_property) and
enrich_owner_mailing are replaced with small fakes that mimic their exact contracts (mutate
Listing objects in place, return a stats dict) -- a real resolver run against the offline SC
roll is out of scope here; see test_resolve_offline_roll_anderson.py for that.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import resolve_anderson_from_roll as ra  # noqa: E402

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


def _row(i: int, **kw) -> Listing:
    base = dict(source="src.seed", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.TAX_LIEN, state="SC", county="Anderson",
                street_address=None, parcel_id=None, owner_name=None, raw={})
    base.update(kw)
    return Listing(**base)


def _seed_board(docs: Path) -> list[Listing]:
    rows = [
        _row(0, owner_name="RESOLVE SMITH"),                       # target: resolvable
        _row(1, owner_name="NOTFOUND JONES"),                      # target: stays unresolved
        _row(2, street_address="1 Main St"),                       # has an address: skip
        _row(3, parcel_id="P-ALREADY", owner_name="RESOLVE X"),    # has a parcel: skip
        _row(4, state="NC", owner_name="RESOLVE Y"),               # wrong state: skip
        _row(5, county="Greenville", owner_name="RESOLVE Z"),      # wrong county: skip
        # A dedupe_key() collision: both lack parcel/street/zip/case_number, so both fall to
        # dedupe_key()'s url fallback -- give them the SAME source_url to force the collision,
        # mirroring the real 'url:https://www.spartanburgcounty.org/' collision found in
        # production data (see the module docstring / HANDOFF.md).
        _row(6, source_url="https://example.test/shared", owner_name="RESOLVE A"),
        _row(7, source_url="https://example.test/shared", owner_name="RESOLVE B"),
    ]
    wa.write_artifact(rows, {"notes": "resolve_anderson_from_roll integration seed"}, docs_dir=docs)
    return rows


async def _fake_resolve_matching_owners(targets: list, concurrency: int = 8) -> dict:
    """Mimics enrich_resolve_name_to_property()'s contract without the offline roll: resolves
    every target whose owner_name contains 'RESOLVE', leaving the rest untouched. Deliberately
    mutates a field (zoning) that is NOT in the module docstring's hand-enumerated list, plus a
    nested raw["gis"] sub-key -- proving _diff_dump() needs no enumeration to catch it."""
    resolved = 0
    for li in targets:
        if "RESOLVE" in (li.owner_name or ""):
            li.parcel_id = f"PARCEL-{li.owner_name.split()[0]}-{li.owner_name.split()[1]}"
            li.street_address = "123 Resolved St"
            li.zoning = "R-1"
            li.raw.setdefault("gis", {})["owner"] = "RESOLVED OWNER"
            li.raw["resolved_from_name"] = {"queried": True, "source": "fake_test"}
            resolved += 1
    return {"targets": len(targets), "resolved": resolved}


async def _fake_owner_mailing(resolved: list, max_concurrency: int = 2) -> dict:
    """Mimics enrich_owner_mailing()'s contract: fills a mailing sub-key for whatever it's given."""
    for li in resolved:
        li.raw.setdefault("gis", {})["mailing"] = "PO BOX 1, ANDERSON SC"
    return {"queried": len(resolved), "resolved": len(resolved)}


async def _fake_resolve_noop(targets: list, concurrency: int = 8) -> dict:
    return {"targets": len(targets), "resolved": 0}


@pytest.fixture
def scratch_repo(tmp_path, monkeypatch):
    """Redirect the script's own REPO (and therefore its board-lock dir and docs dir) to an
    isolated tmp tree, and replace the resolver + owner-mailing calls with fakes -- mirrors
    test_resolver_backfill_parcel_patch_integration.py's own scratch_repo fixture."""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    monkeypatch.setattr(ra, "REPO", repo)
    monkeypatch.setattr(ra.R, "enrich_resolve_name_to_property", _fake_resolve_matching_owners)
    monkeypatch.setattr(ra, "enrich_owner_mailing", _fake_owner_mailing)
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    return repo


def test_is_candidate_matches_exactly_the_address_less_parcel_less_anderson_sc_rows():
    assert ra._is_candidate("SC", "Anderson", "", "") is True
    assert ra._is_candidate("SC", "Anderson County", None, None) is True
    assert ra._is_candidate("SC", "Anderson", "1 Main St", "") is False
    assert ra._is_candidate("SC", "Anderson", "", "P-123") is False
    assert ra._is_candidate("NC", "Anderson", "", "") is False
    assert ra._is_candidate("SC", "Greenville", "", "") is False


def test_diff_dump_catches_an_arbitrary_field_change_with_no_enumeration():
    before = {"zoning": None, "street_address": None, "raw": {"gis": {"owner": "OLD"}}}
    after = {"zoning": "R-1", "street_address": None, "raw": {"gis": {"owner": "NEW", "mailing": "X"}}}
    patch = ra._diff_dump(before, after)
    assert patch == {"zoning": "R-1", "raw": {"gis": {"owner": "NEW", "mailing": "X"}}}


def test_diff_dump_returns_none_when_nothing_changed():
    before = {"zoning": "R-1", "raw": {"gis": {"owner": "SAME"}}}
    after = {"zoning": "R-1", "raw": {"gis": {"owner": "SAME"}}}
    assert ra._diff_dump(before, after) is None


def test_main_resolves_matching_leads_and_leaves_everything_else_alone(scratch_repo, monkeypatch, capsys):
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["resolve_anderson_from_roll.py", "--apply"])

    rc = ra.main()
    assert rc == 0

    rows = wa.load_board(docs)
    by_owner = {li.owner_name: li for li in rows if li.owner_name}
    by_url = {li.source_url: li for li in rows}

    resolved = by_owner["RESOLVE SMITH"]
    assert resolved.parcel_id == "PARCEL-RESOLVE-SMITH"
    assert resolved.street_address == "123 Resolved St"
    assert resolved.zoning == "R-1"
    assert resolved.raw.get("gis", {}).get("owner") == "RESOLVED OWNER"
    assert resolved.raw.get("gis", {}).get("mailing") == "PO BOX 1, ANDERSON SC"

    unresolved = by_owner["NOTFOUND JONES"]
    assert unresolved.parcel_id is None
    assert unresolved.street_address is None
    assert unresolved.zoning is None

    # excluded rows completely untouched
    assert by_url[seed[2].source_url].parcel_id is None
    assert by_url[seed[2].source_url].street_address == "1 Main St"
    assert by_url[seed[3].source_url].parcel_id == "P-ALREADY"
    assert by_url[seed[4].source_url].state == "NC"
    assert by_url[seed[4].source_url].parcel_id is None
    assert by_url[seed[5].source_url].county == "Greenville"
    assert by_url[seed[5].source_url].parcel_id is None

    out = capsys.readouterr().out
    assert "address-less Anderson leads: 4" in out   # seed[0], [1], [6], [7] -- not 2/3/4/5


def test_a_dedupe_key_collision_between_two_candidates_skips_patching_both(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["resolve_anderson_from_roll.py", "--apply"])

    rc = ra.main()
    assert rc == 0

    rows = wa.load_board(docs)
    by_url = {li.source_url: li for li in rows}
    # seed[6] and seed[7] share one source_url/dedupe_key -- both "RESOLVE"-prefixed (the fake
    # would resolve both), but the collision guard must skip patching either.
    assert by_url[seed[6].source_url].parcel_id is None
    assert by_url[seed[7].source_url].parcel_id is None


def test_identity_is_captured_before_resolution_can_change_it(scratch_repo, monkeypatch):
    """Same hazard resolver_backfill_parcel.py's own 'Identity MUST be captured before
    resolution mutates li.parcel_id' comment guards against: a resolved lead's dedupe_key()
    would jump to the parcel branch if computed AFTER resolution -- a DIFFERENT key than the
    unresolved row already on the board. This proves the patch still lands correctly despite
    that, i.e. the key really was captured pre-mutation."""
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    pre_key = Listing.model_validate(seed[0].model_dump()).dedupe_key()
    assert "parcel" not in pre_key.lower()  # sanity: the unresolved row's own key today

    monkeypatch.setattr(sys, "argv", ["resolve_anderson_from_roll.py", "--apply"])
    rc = ra.main()
    assert rc == 0

    rows = wa.load_board(docs)
    resolved = next(li for li in rows if li.owner_name == "RESOLVE SMITH")
    assert resolved.parcel_id == "PARCEL-RESOLVE-SMITH"  # the patch landed on the right row


def test_nothing_resolved_does_not_touch_the_board(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    _seed_board(docs)
    monkeypatch.setattr(ra.R, "enrich_resolve_name_to_property", _fake_resolve_noop)
    before = (docs / "listings.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["resolve_anderson_from_roll.py", "--apply"])

    rc = ra.main()
    assert rc == 0
    assert (docs / "listings.json").read_bytes() == before


def test_dry_run_never_writes_the_board(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    _seed_board(docs)
    before = (docs / "listings.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["resolve_anderson_from_roll.py"])

    rc = ra.main()
    assert rc == 0
    assert (docs / "listings.json").read_bytes() == before
