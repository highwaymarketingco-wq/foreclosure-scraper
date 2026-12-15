"""scripts/backfill_aiken_hampton_parcel_cache_join.py -- the streaming (iter_board_rows(),
never load_board()) rewrite of join_parcel_cache_to_board.py, scoped to Aiken/Hampton SC.

Covers:
  1. _is_candidate() matches exactly Aiken/Hampton SC rows with a parcel_id and excludes
     everything else (wrong state, wrong county, no parcel_id).
  2. _diff_dump() catches an arbitrary field change plus a raw sub-key, with no enumeration
     (same contract as resolve_anderson_from_roll.py's own, reused here verbatim).
  3. main() --apply end-to-end: only real candidates are collected and joined; a cache HIT's
     patch lands (mailing, value, sqft, a numbered situs); a cache MISS and every excluded row
     are left completely untouched; identity is captured BEFORE the join can change it (the
     situs rule can fill street_address from empty).
  4. A dedupe_key() collision between two candidates skips patching both.
  5. dry-run never touches the board.

join_listings() itself runs for REAL (it is pure, local, synchronous logic -- no fake needed);
only parcel_cache.lookup() (the actual on-disk cache read) is replaced with a small fake
returning known hits for specific (county, parcel_id, state) keys, consistent with how every
other test in this project isolates the cache layer from its own disk files.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_aiken_hampton_parcel_cache_join as b  # noqa: E402

from foreclosure_scraper import parcel_cache_join as pcj  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402

_CACHE: dict[tuple[str, str, str], dict] = {
    ("aiken", "P-100", "SC"): {
        "owner": "CACHE OWNER ONE", "owner_mailing": "PO BOX 1, AIKEN SC 29801",
        "market_value": 150000, "tax_value": 140000, "living_sqft": 1800,
        "address": "123 MAIN ST",
    },
    ("hampton", "P-200", "SC"): {
        "owner": "CACHE OWNER TWO", "owner_mailing": "PO BOX 2, HAMPTON SC 29924",
        "address": "OFF SR 1151 EXT",  # not a numbered street -- situs must NOT be written
    },
    ("aiken", "P-999", "SC"): {
        "owner": "CACHE OWNER SHARED", "owner_mailing": "PO BOX 9, AIKEN SC 29801",
    },
}


def _fake_lookup(county: str, parcel_id: str, state: str | None = None):
    return _CACHE.get(((county or "").strip().lower(), parcel_id, state))


def _row(i: int, **kw) -> Listing:
    base = dict(source="src.seed", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.TAX_LIEN, state="SC", county="Aiken",
                street_address=None, parcel_id=None, owner_name=None, raw={})
    base.update(kw)
    return Listing(**base)


def _seed_board(docs: Path) -> list[Listing]:
    rows = [
        _row(0, county="Aiken", parcel_id="P-100"),                    # target: cache HIT
        _row(1, county="Hampton", parcel_id="P-200"),                  # target: cache HIT, non-numbered situs
        _row(2, county="Aiken", parcel_id="P-NOMATCH"),                # target: cache MISS
        _row(3, county="Aiken", parcel_id=None),                       # no parcel_id: skip
        _row(4, county="Greenville", parcel_id="P-100"),                # wrong county: skip
        _row(5, state="NC", county="Aiken", parcel_id="P-100"),        # wrong state: skip
        # A dedupe_key() collision: dedupe_key()'s parcel branch keys by (state, county,
        # normalized parcel_id) alone, so two rows sharing a parcel_id collide regardless of
        # source_url/case_number -- the real-world "a parcel id shared by many distinct
        # addresses" hazard this guard exists for. Both would be real cache hits (P-999 is in
        # _CACHE) if patched individually; the guard must skip patching either.
        _row(6, county="Aiken", parcel_id="P-999"),
        _row(7, county="Aiken", parcel_id="P-999"),
    ]
    wa.write_artifact(rows, {"notes": "aiken_hampton_parcel_cache_join integration seed"}, docs_dir=docs)
    return rows


@pytest.fixture
def scratch_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    monkeypatch.setattr(b, "REPO", repo)
    monkeypatch.setattr(pcj.pc, "lookup", _fake_lookup)
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    return repo


def test_is_candidate_matches_exactly_aiken_hampton_sc_rows_with_a_parcel_id():
    assert b._is_candidate("SC", "Aiken", "P-1") is True
    assert b._is_candidate("SC", "Aiken County", "P-1") is True
    assert b._is_candidate("SC", "Hampton", "P-1") is True
    assert b._is_candidate("SC", "Aiken", "") is False
    assert b._is_candidate("SC", "Aiken", None) is False
    assert b._is_candidate("NC", "Aiken", "P-1") is False
    assert b._is_candidate("SC", "Greenville", "P-1") is False


def test_diff_dump_catches_an_arbitrary_field_change_with_no_enumeration():
    before = {"owner_name": None, "street_address": None, "raw": {"gis": {"mailing": None}}}
    after = {"owner_name": "X", "street_address": None, "raw": {"gis": {"mailing": "PO BOX 1"}}}
    patch = b._diff_dump(before, after)
    assert patch == {"owner_name": "X", "raw": {"gis": {"mailing": "PO BOX 1"}}}


def test_diff_dump_returns_none_when_nothing_changed():
    before = {"owner_name": "SAME", "raw": {"gis": {"mailing": "X"}}}
    after = {"owner_name": "SAME", "raw": {"gis": {"mailing": "X"}}}
    assert b._diff_dump(before, after) is None


def test_main_apply_joins_matching_candidates_and_leaves_everything_else_alone(
        scratch_repo, monkeypatch, capsys):
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["backfill_aiken_hampton_parcel_cache_join.py", "--apply"])

    rc = b.main()
    assert rc == 0

    rows = wa.load_board(docs)
    by_url = {li.source_url: li for li in rows}

    hit0 = by_url[seed[0].source_url]
    assert hit0.owner_name == "CACHE OWNER ONE"
    assert hit0.market_value == 150000
    assert hit0.tax_value == 140000
    assert hit0.living_sqft == 1800
    assert hit0.raw.get("owner_mailing", {}).get("mailing") == "PO BOX 1, AIKEN SC 29801"
    assert hit0.street_address == "123 MAIN ST"  # numbered -- situs written

    hit1 = by_url[seed[1].source_url]
    assert hit1.owner_name == "CACHE OWNER TWO"
    assert hit1.street_address is None  # "OFF SR 1151 EXT" is not numbered -- situs withheld

    miss = by_url[seed[2].source_url]
    assert miss.owner_name is None
    assert miss.street_address is None

    # excluded rows completely untouched
    assert by_url[seed[3].source_url].parcel_id is None
    assert by_url[seed[3].source_url].owner_name is None
    assert by_url[seed[4].source_url].county == "Greenville"
    assert by_url[seed[4].source_url].owner_name is None
    assert by_url[seed[5].source_url].state == "NC"
    assert by_url[seed[5].source_url].owner_name is None

    out = capsys.readouterr().out
    assert "Aiken/Hampton SC candidates (parcel_id present): 5" in out  # 0,1,2,6,7 -- not 3/4/5


def test_a_dedupe_key_collision_between_two_candidates_skips_patching_both(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["backfill_aiken_hampton_parcel_cache_join.py", "--apply"])

    rc = b.main()
    assert rc == 0

    rows = wa.load_board(docs)
    by_url = {li.source_url: li for li in rows}
    # seed[6] and seed[7] share one source_url + case_number (forcing a dedupe_key() collision)
    # and would BOTH be real cache hits on their own -- the collision guard must skip patching
    # either rather than guess which one the cache hit belongs to.
    assert by_url[seed[6].source_url].owner_name is None
    assert by_url[seed[7].source_url].owner_name is None


def test_identity_is_captured_before_the_join_can_change_it(scratch_repo, monkeypatch):
    """The situs rule can fill street_address from empty -- one of dedupe_key()'s own identity
    inputs. Proves the patch still lands on the right row despite that, i.e. the key really
    was captured pre-join, same hazard every other streaming rewrite this week guards against."""
    docs = scratch_repo / "docs"
    seed = _seed_board(docs)
    monkeypatch.setattr(sys, "argv", ["backfill_aiken_hampton_parcel_cache_join.py", "--apply"])

    rc = b.main()
    assert rc == 0

    rows = wa.load_board(docs)
    hit0 = next(li for li in rows if li.source_url == seed[0].source_url)
    assert hit0.street_address == "123 MAIN ST"
    assert hit0.owner_name == "CACHE OWNER ONE"


def test_nothing_matched_does_not_touch_the_board(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    rows = [_row(0, county="Aiken", parcel_id="P-NOMATCH-ONLY")]
    wa.write_artifact(rows, {"notes": "seed"}, docs_dir=docs)
    before = (docs / "listings.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["backfill_aiken_hampton_parcel_cache_join.py", "--apply"])

    rc = b.main()
    assert rc == 0
    assert (docs / "listings.json").read_bytes() == before


def test_dry_run_never_writes_the_board(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    _seed_board(docs)
    before = (docs / "listings.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["backfill_aiken_hampton_parcel_cache_join.py"])

    rc = b.main()
    assert rc == 0
    assert (docs / "listings.json").read_bytes() == before
