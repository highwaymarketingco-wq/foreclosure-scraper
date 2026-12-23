"""patch_existing_rows() (follow-up to append_new_rows()/task_0658b33b, 2026-09-29).

The problem: append_new_rows() solved "add a handful of NEW rows" without load_board()'s full
materialization, but left a gap -- a script that needs to MUTATE a small, known SUBSET of
EXISTING rows (not add, not remove) still had to fall back to load_board()/write_artifact(),
exactly the double materialization now refused on this board's real size.
scripts/resolver_backfill_parcel.py is the concrete, currently-blocked caller: it resolves a
parcel_id for ~1,000-1,500 leads per run and needs to land just those onto the board.

patch_existing_rows() streams the existing board through _iter_board_records() (never
Listing.model_validate()d, never held as a full parsed-dict list) and, for each row, checks its
Listing.dedupe_key() against a small dict of pending patches; a match gets its field updates
applied directly to the raw dict (raw merged, not replaced) before the row is re-encoded and
passed through -- exactly like append_new_rows(), but mutating in place instead of skipping.

Covers, in order:
  1. correctness: a matching row is patched (top-level field + merged raw update), all other
     rows pass through byte-for-byte unchanged, the lazy-detail sidecar round-trips correctly
     for both patched and untouched rows
  2. identity matching: dedupe_key() match via address (no parcel yet -- the resolver's own
     case), no match leaves the row untouched and is reported not_found, a key matching more
     than one row patches all of them and is reported as a duplicate
  3. count-guard: patch_existing_rows's OWN stricter guard (exact match against the manifest's
     sealed record count) fires on ANY mismatch, not just the >10% shrink append_new_rows()
     tolerates; the shared backup-before-overwrite still runs
  4. contracts: board lock enforcement, the manifest verifies after a patch, the patch-only
     size ceiling and its override, independence from the load/append ceilings
  5. edge cases: empty patches dict, patching onto a board that does not exist yet, zero matches
  6. cross-machine patch export (2026-11-19, VM<->origin sync gap): PATCH_EXPORT_DIR, when set,
     drops the raw patches dict as a standalone JSON file -- a side channel so a DIFFERENT
     machine can later replay it via this same function against its own board, without ever
     git-merging the binary board files themselves. Off by default; never blocks the real patch
     even if the export write itself fails.
  7. unknown-top-level-key guard (2026-12-22, found live on VM3: backfill_lien_stack_
     boardwide.py passed {"lien_stack_screened": stamp} with no "raw" wrapper, landing it as a
     bogus top-level field on 43,362 real rows -- invisible to every raw.get(...) check ever
     after). A patch key other than "raw" is only ever correct when it names a real Listing
     field (the resolver's own "parcel_id": ... case); anything else is refused before any
     I/O, export included, rather than silently landing bad data.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType


def _lead(i: int, **kw) -> Listing:
    # House number is i+1, never i: web_artifact._is_valid_street_address() (correctly) treats
    # a leading "0 " as a "no house number assigned" GIS sentinel (_PLACEHOLDER_HOUSE_NUM_RE)
    # and nulls street_address in the PUBLISHED record, which would silently break every
    # address-branch dedupe_key() match in these tests for i == 0.
    base = dict(source=f"src.{i % 2}", source_url=f"https://example.test/u{i}",
               listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
               parcel_id=None, street_address=f"{i + 1} Main St", zip_code="28052",
               raw={"grade": {"overall": "B"}, "comps": [{"addr": f"{i + 1} Elm St"}],
                    "vision": {"parsed": True}})
    base.update(kw)
    return Listing(**base)


@pytest.fixture
def live(tmp_path, monkeypatch):
    """Mirrors test_append_new_rows.py's fixture: tmp/docs is 'the live board' for lock
    enforcement purposes, tmp/logs/.board.lock its lock."""
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setattr(wa, "_live_docs_dir", lambda: docs)
    for var in (wa.BOARD_LOCK_ENV, wa.BOARD_LOCK_TOKEN_ENV):
        monkeypatch.delenv(var, raising=False)
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    return tmp_path


def _seed(docs: Path, n: int = 5) -> list[Listing]:
    leads = [_lead(i) for i in range(n)]
    wa.write_artifact(leads, {"notes": "seed"}, docs_dir=docs)
    return leads


# ===========================================================================
# 1. correctness: patch applied, everything else byte-for-byte unchanged
# ===========================================================================

def test_matching_row_is_patched_top_level_field_and_merged_raw(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    target = seed[2]
    patches = {target.dedupe_key(): {
        "parcel_id": "P999",
        "raw": {"parcel_from_geo": {"source": "nc_onemap_point", "lat": 35.1, "lng": -81.2}},
    }}
    stats = wa.patch_existing_rows(patches, {"notes": "t"}, docs_dir=docs)

    assert stats["written"] is True
    assert stats["existing"] == 5
    assert stats["matched"] == 1
    assert stats["applied"] == 1
    assert stats["not_found"] == 0
    assert stats["total_after"] == 5

    rows = wa.load_board(docs)
    assert len(rows) == 5
    r = next(li for li in rows if li.street_address == target.street_address)
    assert r.parcel_id == "P999"
    assert r.raw.get("parcel_from_geo") == {"source": "nc_onemap_point", "lat": 35.1, "lng": -81.2}
    # pre-existing raw content must survive the merge, not be clobbered
    assert r.raw.get("grade") == {"overall": "B"}
    assert r.raw.get("comps") == target.raw["comps"]
    assert r.raw.get("vision") == {"parsed": True}


def test_unmatched_rows_are_byte_for_byte_unchanged(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    before = json.loads((docs / "listings.json").read_text())
    before_detail = json.loads((docs / "listings_detail.json").read_text())

    target = seed[2]
    wa.patch_existing_rows({target.dedupe_key(): {"parcel_id": "P999"}}, {"notes": "t"},
                           docs_dir=docs)

    after = json.loads((docs / "listings.json").read_text())
    after_detail = json.loads((docs / "listings_detail.json").read_text())
    assert len(after) == 5 and len(after_detail) == 5
    for i in range(5):
        if i == 2:
            continue
        assert after[i] == before[i]
        assert after_detail[i] == before_detail[i]
    assert after[2] != before[2]
    assert after[2]["parcel_id"] == "P999"


def test_lazy_detail_sidecar_round_trips_for_patched_row(tmp_path):
    """A patch that sets a LAZY_DETAIL_KEYS field (e.g. comps) via raw must land in the
    sidecar, not in listings.json directly -- the same split write_artifact()/
    append_new_rows() already enforce."""
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    target = seed[0]
    wa.patch_existing_rows(
        {target.dedupe_key(): {"raw": {"comps": [{"addr": "NEW COMP"}]}}},
        {"notes": "t"}, docs_dir=docs)

    rows = wa.load_board(docs)
    r = next(li for li in rows if li.street_address == target.street_address)
    assert r.raw.get("comps") == [{"addr": "NEW COMP"}]

    plain = json.loads((docs / "listings.json").read_text())
    rec0 = next(r for r in plain if r["street_address"] == target.street_address)
    assert "comps" not in (rec0.get("raw") or {})


def test_multiple_patches_in_one_call(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    patches = {seed[i].dedupe_key(): {"parcel_id": f"P{i}00"} for i in (0, 1, 3)}
    stats = wa.patch_existing_rows(patches, {"notes": "t"}, docs_dir=docs)
    assert stats["matched"] == 3
    assert stats["applied"] == 3
    assert stats["total_after"] == 5

    rows = wa.load_board(docs)
    by_addr = {li.street_address: li.parcel_id for li in rows}
    assert by_addr[seed[0].street_address] == "P000"
    assert by_addr[seed[1].street_address] == "P100"
    assert by_addr[seed[3].street_address] == "P300"
    assert by_addr[seed[2].street_address] is None
    assert by_addr[seed[4].street_address] is None


def test_by_state_and_by_source_on_board_reflect_the_patched_values(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=4)
    target = seed[0]
    wa.patch_existing_rows({target.dedupe_key(): {"state": "SC"}}, {"notes": "t"}, docs_dir=docs)
    meta = json.loads((docs / "run_meta.json").read_text())
    assert meta["by_state"] == {"NC": 3, "SC": 1}
    assert sum(meta["by_source_on_board"].values()) == 4


# ===========================================================================
# 2. identity matching
# ===========================================================================

def test_matches_by_dedupe_key_address_branch_when_no_parcel_exists_yet(tmp_path):
    """The resolver_backfill_parcel.py use case: a lead with no parcel_id yet, matched by its
    address+zip dedupe_key() branch (exactly what Listing.dedupe_key() falls back to)."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address="42 Oak St", zip_code="28052")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key.startswith("addr:")
    stats = wa.patch_existing_rows({key: {"parcel_id": "P42"}}, {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 1
    rows = wa.load_board(docs)
    assert rows[0].parcel_id == "P42"


def test_a_url_fallback_dedupe_key_is_refused_not_applied_to_every_row_that_shares_it(tmp_path):
    """Real incident, 2026-11-06 (Guilford NC): a lead with no parcel_id/street_address/
    case_number falls back to dedupe_key() == f"url:{source_url}" -- not a per-listing identity.
    A generic portal-root source_url shared by thousands of unrelated rows means a patch keyed
    by it would apply to every single one of them, not just the one row the caller meant. This
    must be refused outright, not applied broadly and not silently dropped without saying why."""
    docs = tmp_path / "docs"
    shared_url = "https://bcpwa.ncptscloud.com/"
    seed = [_lead(0, parcel_id=None, street_address=None, source_url=shared_url),
            _lead(1, parcel_id=None, street_address=None, source_url=shared_url)]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == seed[1].dedupe_key() == f"url:{shared_url}"
    stats = wa.patch_existing_rows({key: {"raw": {"jail_booking": {"matched_name": "SOMEONE ELSE"}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == [key]
    assert stats["applied"] == 0
    assert stats["written"] is False
    rows = wa.load_board(docs)
    assert all("jail_booking" not in (r.raw or {}) for r in rows), (
        "a url: fallback key must never patch ANY row, including the one the caller actually meant"
    )


def test_a_unique_per_record_url_fallback_key_is_patched_not_refused(tmp_path):
    """Refined 2026-11-23, found live on NC incarceration backfill: a url: fallback key is
    only unsafe when it matches MORE THAN ONE row. A jail roster's own docket detail page
    (one per booking, not a shared portal root) is a genuinely unique per-record identity --
    blanket-refusing every url: key regardless of actual multiplicity was discarding 100% of
    that lane's real enrichment work, every cycle, forever."""
    docs = tmp_path / "docs"
    unique_url = "https://example.test/docket/72098165/12/wendy-michelle-mcdonald/"
    seed = [_lead(0, parcel_id=None, street_address=None, source_url=unique_url),
            _lead(1)]  # an unrelated, normally-keyed row sharing the board
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == f"url:{unique_url}"

    stats = wa.patch_existing_rows({key: {"raw": {"jail_booking": {"matched_name": "WENDY MCDONALD"}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == []
    assert stats["applied"] == 1
    assert stats["written"] is True

    rows = wa.load_board(docs)
    matched = next(li for li in rows if li.source_url == unique_url)
    assert matched.raw.get("jail_booking") == {"matched_name": "WENDY MCDONALD"}
    other = next(li for li in rows if li.source_url != unique_url)
    assert "jail_booking" not in (other.raw or {})


def test_an_addr_fallback_dedupe_key_is_refused_not_applied_to_every_row_that_shares_it(tmp_path):
    """Extended 2026-12-15, found read-only against the real board: Greenville/York/Lexington
    SC carry ~20 addr: keys / ~50-60 rows where a generic highway-frontage address with no
    house number ("Hwy 276", "Hwy 21 S") is shared by 2-4 GENUINELY DISTINCT real properties.
    Exact same shape as the url: fallback risk above, and the defect class _normalize_addr()'s
    own docstring already documents from a 2026-09-11 incident -- its fix (preserving the
    unit/lot designator) does not help a bare highway name, which has no unit/lot to preserve.
    A patch keyed by it must be refused outright, not applied to every distinct property that
    happens to share that generic address."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address="12 Hwy 276", zip_code=None,
                  state="SC", county="Greenville"),
            _lead(1, parcel_id=None, street_address="12 Hwy 276", zip_code=None,
                  state="SC", county="Greenville")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == seed[1].dedupe_key() == "addr:12 hwy 276|SC:greenville"
    stats = wa.patch_existing_rows({key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == [key]
    assert stats["applied"] == 0
    assert stats["written"] is False
    rows = wa.load_board(docs)
    assert all("gis_attrs_full" not in (r.raw or {}) for r in rows), (
        "an addr: fallback key shared by distinct properties must never patch ANY of "
        "them, including the one the caller actually meant"
    )


def test_a_unique_per_record_addr_fallback_key_is_patched_not_refused(tmp_path):
    """The flip side: a real, specific street address that happens to use the addr:
    branch (no parcel_id yet -- the common pre-enrich case) and matches exactly one row
    must still be patched normally. Blanket-refusing every addr: key regardless of actual
    multiplicity would discard real, correct per-property enrichment for the overwhelming
    majority of addr: keys, which DO have a specific street number."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address="123 Main St", zip_code=None,
                  state="SC", county="Greenville"),
            _lead(1, parcel_id=None, street_address="12 Hwy 276", zip_code=None,
                  state="SC", county="Greenville")]  # unrelated, normally-keyed row sharing the board
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == "addr:123 main st|SC:greenville"

    stats = wa.patch_existing_rows({key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == []
    assert stats["applied"] == 1
    assert stats["written"] is True

    rows = wa.load_board(docs)
    matched = next(li for li in rows if li.street_address == "123 Main St")
    assert matched.raw.get("gis_attrs_full") == {"nbr_bedroom": 3}
    other = next(li for li in rows if li.street_address == "12 Hwy 276")
    assert "gis_attrs_full" not in (other.raw or {})


def test_a_pure_digit_case_fallback_key_is_refused_not_applied_to_every_row_that_shares_it(tmp_path):
    """Extended 2026-12-15, found read-only against the real board: a whole-board census of
    all 44,787 case: keys found 77 colliding, 157 rows -- 75 (97%) the SAME real case/person
    (an exact duplicate scrape, or the same notice re-published under a different URL -- SC/NC
    publication requirements produce exactly this), correctly left on the default apply-to-all
    path, but 2 (both from counties_sc's orangeburgscrod.org ROD scraper) are GENUINELY
    DIFFERENT real liens against unrelated people that collide only because that source stores
    a per-table recorder instrument number in the case_number field, and Orangeburg's instrument
    numbering is not unique across its independently-sequenced FederalLiens/MechLiens tables.
    Told apart from a real court case number (which always embeds a letter type code -- cp, e,
    m, t) by containing no letter at all -- verified zero false positives across all 17 real
    same-case collisions plus these 2 real problem keys. A patch keyed by a pure-digit case:
    key must be refused outright, not applied to every unrelated lien that happens to share
    that source's reused instrument number."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address=None, zip_code=None,
                  state="SC", county="Orangeburg", case_number="2025000021"),
            _lead(1, parcel_id=None, street_address=None, zip_code=None,
                  state="SC", county="Orangeburg", case_number="2025000021")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == seed[1].dedupe_key() == "case:SC:orangeburg:2025000021"
    stats = wa.patch_existing_rows({key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == [key]
    assert stats["applied"] == 0
    assert stats["written"] is False
    rows = wa.load_board(docs)
    assert all("gis_attrs_full" not in (r.raw or {}) for r in rows), (
        "a pure-digit case: key shared by unrelated liens must never patch ANY of "
        "them, including the one the caller actually meant"
    )


def test_a_real_court_case_fallback_key_is_patched_not_refused(tmp_path):
    """The flip side: a real court case number (one that embeds a letter type code, the SC/NC
    convention for every genuine court case) that matches exactly one row -- or, per the real
    board's own dominant collision pattern, matches two rows that are the SAME real case
    re-published under a different source URL -- must still be patched normally. Blanket-
    refusing every case: key regardless of content would discard real, correct enrichment for
    the 97% of real case: collisions that are genuinely the same case, and all genuinely unique
    case: keys (44,710 of 44,787 on the real board)."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address=None, zip_code=None,
                  state="SC", county="Lexington", case_number="2025-CP-32-04916",
                  source_url="https://www.scpublicnotices.com/Details.aspx?ID=649874"),
            _lead(1, parcel_id=None, street_address=None, zip_code=None,
                  state="SC", county="Lexington", case_number="2025-CP-32-04916",
                  source_url="https://www.scpublicnotices.com/Details.aspx?ID=651094")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == "case:SC:lexington:2025cp3204916"

    stats = wa.patch_existing_rows({key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == []
    assert stats["applied"] == 2
    assert stats["duplicate_key_matches"] == 1
    assert stats["written"] is True

    rows = wa.load_board(docs)
    assert all(li.raw.get("gis_attrs_full") == {"nbr_bedroom": 3} for li in rows)


def test_a_pure_digit_case_key_whose_collision_is_actually_the_same_case_is_still_refused(tmp_path):
    """The known, accepted imprecision documented in the case: guard's own comment above. Found
    read-only against the real board: case:NC:mitchell:2603052 (source
    national.courtlistener_bankruptcy, raw case_number "26-03052" -- a federal bankruptcy
    adversary docket; unlike SC/NC state civil filings, a federal docket number carries no
    letter type code) has exactly 2 colliding rows that are an EXACT duplicate scrape --
    identical defendant ("Ferreira v. Presley Oaks Apartments") AND identical source_url on
    both -- one of the genuinely SAFE same-case collisions, not a cross-contamination risk.
    `_is_weak_case_key()` flags it anyway, since it only looks at digit-vs-letter, never at
    whether a collision actually disagrees -- so this key's patch is needlessly refused rather
    than applied. Deliberately not fixed: the only cheap way to recover it would be trusting
    the scraped `defendant` field -- soft text, not a validated identity -- to decide a safety
    question, which could silently create a false NEGATIVE (two different people, generic or
    blank defendant text) the next time -- a strictly worse failure than the one being traded
    away here. Pinned so a future change to this heuristic consciously revisits the tradeoff
    instead of silently flipping it either direction."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id=None, street_address=None, zip_code=None,
                  state="NC", county="Mitchell", case_number="26-03052",
                  defendant="Ferreira v. Presley Oaks Apartments",
                  source="national.courtlistener_bankruptcy",
                  source_url="https://www.courtlistener.com/docket/73614722/x"),
            _lead(1, parcel_id=None, street_address=None, zip_code=None,
                  state="NC", county="Mitchell", case_number="26-03052",
                  defendant="Ferreira v. Presley Oaks Apartments",
                  source="national.courtlistener_bankruptcy",
                  source_url="https://www.courtlistener.com/docket/73614722/x")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == seed[1].dedupe_key() == "case:NC:mitchell:2603052"

    stats = wa.patch_existing_rows({key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == [key]
    assert stats["applied"] == 0
    assert stats["written"] is False

    rows = wa.load_board(docs)
    assert all("gis_attrs_full" not in (r.raw or {}) for r in rows), (
        "documents the accepted tradeoff: this safe, same-case duplicate is needlessly "
        "refused rather than applied, because the guard cannot cheaply tell it apart from "
        "a real cross-contamination risk using the key string alone"
    )


def test_a_zero_placeholder_parcel_no_longer_shares_one_key_across_real_properties(tmp_path):
    """The Spartanburg SC gap flagged in HANDOFF.md item 91's reference table, now closed
    in models._normalize_parcel() itself, not in a patch_existing_rows() guard: raw
    parcel_id="0" used to normalize to a non-empty value, so every Spartanburg row with
    no real parcel shared ONE key, parcel:SC:spartanburg:0 -- 853 real, distinct properties
    on the live board (confirmed by direct census, 2026-12-15). A patch keyed to it would
    have wrongly overwritten all 853. _normalize_parcel() now rejects an all-zero value the
    same way it already rejects a digitless one (the Pinehurst fix,
    test_digitless_parcel_guard.py), so dedupe_key() falls through to each row's own address
    instead -- no guard needed here, because the key is no longer ambiguous in the first
    place. This confirms the fix at the patch_existing_rows() boundary: patching by the key
    a real caller computes today reaches exactly the one intended row."""
    docs = tmp_path / "docs"
    seed = [_lead(0, parcel_id="0", street_address="625 Mosque Ln", zip_code=None,
                  state="SC", county="Spartanburg"),
            _lead(1, parcel_id="0", street_address="433 Cripps Pink Pl", zip_code=None,
                  state="SC", county="Spartanburg"),
            _lead(2, parcel_id="0", street_address="906 Saint Elmos Ct", zip_code=None,
                  state="SC", county="Spartanburg")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)

    keys = {li.dedupe_key() for li in seed}
    assert len(keys) == 3, "each row must key off its own address now, not a shared parcel:...:0"
    assert all(k.startswith("addr:") for k in keys)

    target_key = seed[0].dedupe_key()
    stats = wa.patch_existing_rows({target_key: {"raw": {"gis_attrs_full": {"nbr_bedroom": 3}}}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 1
    assert stats["duplicate_key_matches"] == 0
    assert stats["unsafe_identity_skipped"] == []

    rows = wa.load_board(docs)
    patched = [r for r in rows if (r.raw or {}).get("gis_attrs_full")]
    assert len(patched) == 1, "exactly one of the three real properties should be touched"
    assert patched[0].street_address == "625 Mosque Ln"


def test_no_match_is_reported_not_found_and_touches_nothing(tmp_path):
    docs = tmp_path / "docs"
    _seed(docs, n=3)
    before = (docs / "listings.json").read_bytes()
    stats = wa.patch_existing_rows({"addr:9999 nowhere st|00000": {"parcel_id": "PX"}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["matched"] == 0
    assert stats["applied"] == 0
    assert stats["not_found"] == 1
    assert stats["written"] is False
    assert (docs / "listings.json").read_bytes() == before


def test_key_matching_more_than_one_row_patches_all_and_is_flagged_duplicate(tmp_path):
    """A dedupe_key() shared by two on-board rows (the board already has a duplicate under
    that key -- dedupe()'s own job is to prevent this, but patch_existing_rows must not
    silently patch only one of them or crash)."""
    docs = tmp_path / "docs"
    # Two rows with the SAME address+zip (and no parcel) share one dedupe_key().
    seed = [_lead(0, parcel_id=None, street_address="7 Shared St", zip_code="28052",
                 source="src.a"),
            _lead(1, parcel_id=None, street_address="7 Shared St", zip_code="28052",
                 source="src.b")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    key = seed[0].dedupe_key()
    assert key == seed[1].dedupe_key()

    stats = wa.patch_existing_rows({key: {"parcel_id": "P7"}}, {"notes": "t"}, docs_dir=docs)
    assert stats["matched"] == 1          # one PATCH KEY matched
    assert stats["applied"] == 2          # but it hit two rows
    assert stats["duplicate_key_matches"] == 1

    rows = wa.load_board(docs)
    assert all(li.parcel_id == "P7" for li in rows)


# ===========================================================================
# 3. count-guard: stricter than append_new_rows()'s
# ===========================================================================

def test_count_mismatch_against_the_manifest_raises_before_writing(tmp_path):
    """A 1-row-out-of-20 mismatch (5%) is well under append_new_rows()'s 10% shrink tolerance
    -- proving patch_existing_rows()'s guard is a genuinely STRICTER, exact-equality check, not
    just a re-use of the loose one. Provoked by hand-editing the manifest's recorded count for
    listings.json, the same way a torn write or a stale manifest would."""
    docs = tmp_path / "docs"
    seed = _seed(docs, n=20)
    manifest_path = docs / wa.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    manifest["files"]["listings.json"]["records"] = 19   # poison: board has 20, manifest says 19
    manifest_path.write_text(json.dumps(manifest))

    target = seed[0]
    with pytest.raises(wa.BoardPatchCountMismatch, match="19"):
        wa.patch_existing_rows({target.dedupe_key(): {"parcel_id": "PX"}}, {"notes": "t"},
                               docs_dir=docs)
    # nothing was written
    assert json.loads((docs / "listings.json").read_text())[0]["parcel_id"] is None


def test_backup_still_runs_even_though_the_shrink_check_is_a_no_op(tmp_path):
    """_count_guard_and_backup is still shared for its backup-before-overwrite side effect --
    the shrink check inside it is a no-op here (patch never changes the count), but the backup
    must still happen."""
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                           docs_dir=docs)
    backups = list((docs.parent / "backups").glob("listings_*.json"))
    assert len(backups) >= 1


# ===========================================================================
# 3b. crash safety: a disk-full write must not lose a patch that already made it to the
# authoritative parts-gate -- reproduces the 2026-10-30/31 bop_federal incident (5
# consecutive identical ENOSPC crashes, same matches lost every time, because the
# throwaway plain-fallback files were written BEFORE the real parts-gate shards)
# ===========================================================================

def test_a_crash_writing_the_throwaway_plain_fallback_still_banks_the_patch_in_the_parts_gate(
    tmp_path, monkeypatch,
):
    """listings.json/listings_detail.json are gitignored, non-authoritative, and regenerated
    by any later successful write (feedback_gitignored_plain_fallback_survives_merges) -- the
    REAL, committed data is the listings_part_NNN.json.gz shards. If disk runs out while
    writing the throwaway files, the patch must already be in the parts-gate: losing the
    display files is cheap, losing a fully-computed patch because it never reached the parts
    write is not."""
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    real_commit = wa._ArrayFileWriter.commit

    def flaky_commit(self):
        if self.path.name == "listings_detail.json":
            raise OSError(28, "No space left on device")
        real_commit(self)

    # patch_existing_rows() now streams listings.json/listings_detail.json through
    # _ArrayFileWriter (2026-11-05 memory fix) instead of a single _atomic_write_bytes call,
    # so the disk-full simulation has to land on ITS commit step instead -- same failure, same
    # file, same required outcome: the parts-gate write (which happens, and is durably
    # committed, earlier and independently) must not be undone by a later display-twin failure.
    monkeypatch.setattr(wa._ArrayFileWriter, "commit", flaky_commit)
    with pytest.raises(OSError):
        wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                               docs_dir=docs)

    import gzip
    part_bytes = gzip.decompress((docs / "listings_part_000.json.gz").read_bytes())
    rows = json.loads(part_bytes)
    patched = [r for r in rows if r.get("parcel_id") == "P0"]
    assert len(patched) == 1, (
        "the patch never reached the parts-gate before the crash -- a disk-full write lost "
        "real, already-computed data instead of only the regenerable display files"
    )


# ===========================================================================
# 4. contracts: lock, manifest, size ceiling
# ===========================================================================

def test_refuses_the_live_board_without_the_lock(live):
    docs = live / "docs"
    with wa.board_lock(live, owner="seed"):
        seed = _seed(docs, n=3)
    with pytest.raises(wa.BoardLockNotHeld):
        wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                               docs_dir=docs)


def test_succeeds_under_the_lock(live):
    docs = live / "docs"
    with wa.board_lock(live, owner="seed"):
        seed = _seed(docs, n=3)
    with wa.board_lock(live, owner="t"):
        stats = wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}},
                                       {"notes": "t"}, docs_dir=docs)
    assert stats["written"] is True


def test_manifest_verifies_after_a_patch(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"},
                           seed[1].dedupe_key(): {"parcel_id": "P1"}},
                          {"notes": "t"}, docs_dir=docs)
    result = wa.verify_manifest(docs)
    assert result["ok"] is True, result["problems"]
    assert result["count"] == 5


def test_patch_size_state_is_ok_for_a_small_board(tmp_path):
    docs = tmp_path / "docs"
    _seed(docs, n=5)
    st = wa.board_patch_size_state(docs)
    assert st["ok"] is True


def test_patch_refuses_over_its_own_ceiling(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    monkeypatch.setenv("BOARD_PATCH_MAX_SOURCE_MB", "0.0001")
    with pytest.raises(wa.BoardLoadTooLarge) as ei:
        wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                               docs_dir=docs)
    assert "over the 0 MB ceiling" in str(ei.value)


def test_patch_allow_large_overrides_the_ceiling_for_one_run(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    monkeypatch.setenv("BOARD_PATCH_MAX_SOURCE_MB", "0.0001")
    monkeypatch.setenv("BOARD_PATCH_ALLOW_LARGE", "1")
    stats = wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                                   docs_dir=docs)
    assert stats["written"] is True


def test_patch_ceiling_is_independent_of_load_and_append_ceilings(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=5)
    monkeypatch.setenv("BOARD_LOAD_MAX_SOURCE_MB", "0.0001")
    monkeypatch.setenv("BOARD_APPEND_MAX_SOURCE_MB", "0.0001")
    stats = wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P0"}}, {"notes": "t"},
                                   docs_dir=docs)
    assert stats["written"] is True


# ===========================================================================
# 5. edge cases
# ===========================================================================

def test_empty_patches_is_a_no_op_and_touches_nothing(tmp_path):
    docs = tmp_path / "docs"
    _seed(docs, n=3)
    before = (docs / "listings.json").read_bytes()
    stats = wa.patch_existing_rows({}, {"notes": "t"}, docs_dir=docs)
    assert stats == {"existing": None, "patches": 0, "matched": 0, "applied": 0,
                     "not_found": 0, "duplicate_key_matches": 0, "written": False,
                     "total_after": None, "unsafe_identity_skipped": []}
    assert (docs / "listings.json").read_bytes() == before


def test_patching_a_board_that_does_not_exist_yet_reports_not_found_and_writes_nothing(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    stats = wa.patch_existing_rows({"addr:1 nowhere st|00000": {"parcel_id": "PX"}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats == {"existing": 0, "patches": 1, "matched": 0, "applied": 0, "not_found": 1,
                     "duplicate_key_matches": 0, "written": False, "total_after": 0,
                     "unsafe_identity_skipped": []}
    assert not (docs / "listings.json").exists()


def test_all_patches_unmatched_writes_nothing(tmp_path):
    docs = tmp_path / "docs"
    _seed(docs, n=3)
    stats = wa.patch_existing_rows({"addr:nope|00000": {"parcel_id": "PX"},
                                   "addr:also nope|00000": {"parcel_id": "PY"}},
                                  {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 0
    assert stats["not_found"] == 2
    assert stats["written"] is False
    assert not (docs.parent / "backups").exists() or not list(
        (docs.parent / "backups").glob("listings_*.json"))


# ===========================================================================
# 6b. unknown-top-level-key guard
# ===========================================================================

def test_a_raw_payload_without_the_raw_wrapper_is_refused_not_silently_misfiled(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    # Exactly the real bug: a caller meant to update raw, forgot the "raw" wrapper.
    bad = {seed[0].dedupe_key(): {"lien_stack_screened": {"checked_at": "x", "matched": False}}}
    with pytest.raises(ValueError, match="lien_stack_screened"):
        wa.patch_existing_rows(bad, {"notes": "t"}, docs_dir=docs)
    # Refused before any write and before the board-lock/count-guard machinery even runs.
    rows = wa.load_board(docs)
    assert all(not (li.raw or {}).get("lien_stack_screened") for li in rows)


def test_a_real_top_level_listing_field_is_still_allowed(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    stats = wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P1"}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 1


def test_guard_checks_every_patch_in_the_dict_not_just_the_first(tmp_path):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    bad = {seed[0].dedupe_key(): {"parcel_id": "P1"},
           seed[1].dedupe_key(): {"not_a_real_field": "x"}}
    with pytest.raises(ValueError, match="not_a_real_field"):
        wa.patch_existing_rows(bad, {"notes": "t"}, docs_dir=docs)


def test_guard_applies_on_the_board_db_route_too(tmp_path, monkeypatch):
    from foreclosure_scraper import board_db

    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    docs = tmp_path / "docs"
    seed = _seed(docs, n=2)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    try:
        with pytest.raises(ValueError, match="lien_stack_screened"):
            wa.patch_existing_rows(
                {seed[0].dedupe_key(): {"lien_stack_screened": {"matched": False}}},
                {"notes": "t"}, docs_dir=docs)
    finally:
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()


# ===========================================================================
# 6. cross-machine patch export
# ===========================================================================

def test_export_dir_unset_writes_no_export_and_behaves_exactly_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv("PATCH_EXPORT_DIR", raising=False)
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    stats = wa.patch_existing_rows({seed[0].dedupe_key(): {"parcel_id": "P1"}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 1
    assert not list(tmp_path.glob("**/*export*"))


def test_export_dir_set_writes_patches_and_still_applies_the_real_patch(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    export_dir = tmp_path / "patch_export"
    monkeypatch.setenv("PATCH_EXPORT_DIR", str(export_dir))

    target = seed[1]
    patches = {target.dedupe_key(): {"parcel_id": "P2", "raw": {"foo": "bar"}}}
    stats = wa.patch_existing_rows(patches, {"notes": "export test"}, docs_dir=docs)

    assert stats["applied"] == 1
    rows = wa.load_board(docs)
    r = next(li for li in rows if li.street_address == target.street_address)
    assert r.parcel_id == "P2"

    exported = list(export_dir.glob("*.json"))
    assert len(exported) == 1
    payload = json.loads(exported[0].read_text())
    assert payload["patches"] == patches
    assert payload["summary"] == {"notes": "export test"}
    assert payload["docs_dir"] == str(docs)
    assert "exported_at" in payload


def test_export_dir_unwritable_still_applies_the_real_patch(tmp_path, monkeypatch):
    """A broken export path (e.g. points at a file, not a directory) must never block the
    actual board patch -- the side channel degrades silently, the real work does not."""
    docs = tmp_path / "docs"
    seed = _seed(docs, n=3)
    blocked = tmp_path / "not_a_directory"
    blocked.write_text("i am a file, not a dir")
    monkeypatch.setenv("PATCH_EXPORT_DIR", str(blocked))

    target = seed[0]
    stats = wa.patch_existing_rows({target.dedupe_key(): {"parcel_id": "P3"}},
                                   {"notes": "t"}, docs_dir=docs)
    assert stats["applied"] == 1
    rows = wa.load_board(docs)
    r = next(li for li in rows if li.street_address == target.street_address)
    assert r.parcel_id == "P3"


def test_export_captures_patches_stripped_of_nothing_even_unsafe_url_keys(tmp_path, monkeypatch):
    """The export captures the CALLER's raw patches dict, before the unsafe-identity (url:)
    strip -- the replaying side independently re-derives that same guard on its own call, so
    exporting pre-strip is simplest and loses nothing. Uses a url: key that is actually unsafe
    (shared by two on-board rows, the Guilford pattern) -- a url: key the guard lets through
    (matching zero or one row) is not a "stripped" case at all, see the dedicated tests above."""
    docs = tmp_path / "docs"
    shared_url = "https://example.test/shared-root"
    seed = [_lead(0, parcel_id=None, street_address=None, source_url=shared_url),
            _lead(1, parcel_id=None, street_address=None, source_url=shared_url)]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    export_dir = tmp_path / "patch_export"
    monkeypatch.setenv("PATCH_EXPORT_DIR", str(export_dir))

    patches = {f"url:{shared_url}": {"parcel_id": "SHOULD_NOT_APPLY"}}
    stats = wa.patch_existing_rows(patches, {"notes": "t"}, docs_dir=docs)
    assert stats["unsafe_identity_skipped"] == [f"url:{shared_url}"]
    assert stats["written"] is False

    exported = list(export_dir.glob("*.json"))
    assert len(exported) == 1
    payload = json.loads(exported[0].read_text())
    assert payload["patches"] == patches
