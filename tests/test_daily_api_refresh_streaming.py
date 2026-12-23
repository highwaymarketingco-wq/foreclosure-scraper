"""scripts/daily_api_refresh.py's 2026-12-22 lock-scope + freshness rewrite.

Covers:
  1. _stream_prior() only keeps rows whose source is in TRACKED_SOURCES -- the streaming
     filter that replaces the old load_board() full-board materialization.
  2. _build_patches(): a first-time-seen miss gets refresh_tracking_started stamped but is
     NEVER immediately eligible for no_longer_listed (the old last_seen is months-stale and
     would mass-flag everything on day one -- see module docstring point 3).
  3. Once a row has been tracked-and-missed past its source's day threshold, it is counted
     in would_delist, and only actually WRITES listing_status="no_longer_listed" when
     apply_status=True.
  4. A relisted row (previously flagged, now matched again) clears listing_status/
     delisted_since.
  5. --dry-run makes ZERO calls to patch_existing_rows/append_new_rows (monkeypatched to
     raise if called) -- proves nothing is written.
  6. main() holds no board lock during the fetch phase (the scrapers run before board_lock
     is ever entered).
  7. A BoardLockBusy at the final write is caught gracefully: main() returns 0, nothing
     crashes, the reason is in the printed output.
  8. The run-level error-rate guard aborts before any board interaction when enough
     sources hard-error.
  9. national.hud_homestore is not in DEFAULT_SLUGS; sc_public_index's Charleston-only
     fetch calls only _curl_search_county("charleston"), never the nodriver county path.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import daily_api_refresh as dar  # noqa: E402

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402

TODAY = date.today().isoformat()


def _row(i: int, source: str, **kw) -> Listing:
    base = dict(source=source, source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Henderson",
                street_address=f"{i} Fake Ln", raw={})
    base.update(kw)
    return Listing(**base)


@pytest.fixture
def scratch_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    monkeypatch.setattr(dar, "REPO", repo)
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    return repo


def test_stream_prior_filters_to_tracked_sources_only(scratch_repo):
    docs = scratch_repo / "docs"
    rows = [
        _row(0, "national.fannie_homepath"),
        _row(1, "some.other.scraper.not_tracked"),
        _row(2, "national.sc_public_index"),
    ]
    wa.write_artifact(rows, {"notes": "seed"}, docs_dir=docs)
    prior = dar._stream_prior(docs, dar.TRACKED_SOURCES)
    assert {li.source for li in prior} == {"national.fannie_homepath", "national.sc_public_index"}


def test_first_time_miss_gets_grace_no_immediate_delist():
    li = _row(0, "national.distressed")  # no raw fields yet: never tracked before
    patches, new_rows, would_delist, newly_tracked = dar._build_patches(
        [li], fresh_by_id={}, apply_status=True, today=TODAY)
    assert newly_tracked == 1
    assert would_delist == {}  # grace period: never flagged on the very first run
    key = li.dedupe_key()
    assert patches[key]["raw"]["refresh_tracking_started"] == TODAY
    assert patches[key]["raw"]["refresh_misses"] == 1
    assert "listing_status" not in patches[key]["raw"]


def test_miss_past_threshold_counts_but_only_writes_when_apply_status():
    stale_date = (date.today() - timedelta(days=dar.DEFAULT_DELIST_DAYS + 1)).isoformat()
    li = _row(0, "national.distressed",
              raw={"refresh_tracking_started": stale_date, "last_refresh_seen": stale_date,
                   "refresh_misses": 3})

    patches, _, would_delist, newly_tracked = dar._build_patches(
        [li], fresh_by_id={}, apply_status=False, today=TODAY)
    assert newly_tracked == 0
    assert would_delist == {"national.distressed": 1}
    assert "listing_status" not in patches[li.dedupe_key()]["raw"]  # counted, not written

    patches2, _, would_delist2, _ = dar._build_patches(
        [li], fresh_by_id={}, apply_status=True, today=TODAY)
    assert would_delist2 == {"national.distressed": 1}
    raw2 = patches2[li.dedupe_key()]["raw"]
    assert raw2["listing_status"] == "no_longer_listed"
    assert raw2["delisted_since"] == TODAY


def test_thin_or_blocked_source_is_not_miss_counted():
    # foreclosure.com-style 403 block: 0 fresh rows this run -- its prior rows must be
    # left completely untouched, not counted as a miss (we don't know they're gone, the
    # SITE was blocked, not the listing).
    li = _row(0, "national.foreclosure_dot_com")
    patches, new_rows, would_delist, newly_tracked = dar._build_patches(
        [li], fresh_by_id={}, apply_status=True, today=TODAY,
        healthy={"national.distressed"})  # foreclosure_dot_com NOT in healthy this run
    assert patches == {}
    assert new_rows == []
    assert would_delist == {}
    assert newly_tracked == 0


def test_relisted_row_clears_the_flag():
    li = _row(0, "national.distressed",
              raw={"refresh_tracking_started": "2026-11-01",
                   "listing_status": "no_longer_listed", "delisted_since": "2026-11-20"})
    fresh = _row(0, "national.distressed")  # same identity, seen again today
    sid = dar._sid(li)
    patches, _, would_delist, _ = dar._build_patches(
        [li], fresh_by_id={sid: fresh}, apply_status=True, today=TODAY)
    assert would_delist == {}
    raw = patches[li.dedupe_key()]["raw"]
    assert raw["listing_status"] is None
    assert raw["delisted_since"] is None
    assert raw["last_refresh_seen"] == TODAY


@pytest.mark.asyncio
async def test_dry_run_never_writes(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    wa.write_artifact([_row(0, "national.distressed")], {"notes": "seed"}, docs_dir=docs)

    def _boom(*a, **kw):
        raise AssertionError("dry-run must never write")
    monkeypatch.setattr(dar, "patch_existing_rows", _boom)
    monkeypatch.setattr(dar, "append_new_rows", _boom)

    async def _fake_fetch(allow):
        li = _row(0, "national.distressed")
        return [li], {"national.distressed": 5}, {}

    async def _fake_sc():
        return [], None

    monkeypatch.setattr(dar, "_fetch_browserless", _fake_fetch)
    monkeypatch.setattr(dar, "_fetch_sc_public_index_charleston", _fake_sc)

    rc = await dar._run(docs, TODAY, dry_run=True, apply_status=False)
    assert rc == 0


@pytest.mark.asyncio
async def test_lock_busy_is_caught_gracefully(scratch_repo, monkeypatch, capsys):
    docs = scratch_repo / "docs"
    wa.write_artifact([_row(0, "national.distressed")], {"notes": "seed"}, docs_dir=docs)

    async def _fake_fetch(allow):
        return [_row(0, "national.distressed")], {"national.distressed": 5}, {}

    async def _fake_sc():
        return [], None

    monkeypatch.setattr(dar, "_fetch_browserless", _fake_fetch)
    monkeypatch.setattr(dar, "_fetch_sc_public_index_charleston", _fake_sc)

    import contextlib

    @contextlib.contextmanager
    def _always_busy(*a, **kw):
        raise wa.BoardLockBusy(Path("fake-lock"), 999999, "other_writer")
        yield  # pragma: no cover

    monkeypatch.setattr(dar, "board_lock", _always_busy)

    rc = await dar._run(docs, TODAY, dry_run=False, apply_status=False)
    assert rc == 0
    out = capsys.readouterr().out
    assert "deferred" in out
    assert "is held by pid" in out


@pytest.mark.asyncio
async def test_high_error_rate_aborts_before_any_board_write(scratch_repo, monkeypatch):
    docs = scratch_repo / "docs"
    wa.write_artifact([_row(0, "national.distressed")], {"notes": "seed"}, docs_dir=docs)

    async def _fake_fetch(allow):
        errors = {s: "boom" for s in list(allow)[: max(1, len(allow) // 2 + 1)]}
        return [], {}, errors

    async def _fake_sc():
        return [], "sc also failed"

    monkeypatch.setattr(dar, "_fetch_browserless", _fake_fetch)
    monkeypatch.setattr(dar, "_fetch_sc_public_index_charleston", _fake_sc)

    def _boom(*a, **kw):
        raise AssertionError("must not touch the board on a high error-rate abort")
    monkeypatch.setattr(dar, "patch_existing_rows", _boom)
    monkeypatch.setattr(dar, "append_new_rows", _boom)

    rc = await dar._run(docs, TODAY, dry_run=False, apply_status=False)
    assert rc == 5


@pytest.mark.asyncio
async def test_skip_new_rows_applies_patches_but_never_appends(scratch_repo, monkeypatch):
    """2026-12-22: freshness stamps (patches on rows the board already has) may be
    applied without also appending genuinely-new rows -- the latter need a source/
    lead-type breakdown and hand-read first. skip_new_rows=True must call
    patch_existing_rows() for the matched row but never append_new_rows() at all,
    even though a new row was scraped this run."""
    docs = scratch_repo / "docs"
    existing = _row(0, "national.distressed")
    wa.write_artifact([existing], {"notes": "seed"}, docs_dir=docs)

    async def _fake_fetch(allow):
        matched_again = _row(0, "national.distressed")  # same identity -> patched
        brand_new = _row(1, "national.distressed")      # different identity -> new_rows
        return [matched_again, brand_new], {"national.distressed": 5}, {}

    async def _fake_sc():
        return [], None

    monkeypatch.setattr(dar, "_fetch_browserless", _fake_fetch)
    monkeypatch.setattr(dar, "_fetch_sc_public_index_charleston", _fake_sc)

    append_calls = []
    monkeypatch.setattr(dar, "append_new_rows",
                        lambda *a, **kw: append_calls.append((a, kw)) or {"applied": 0})

    patch_calls = []
    real_patch = dar.patch_existing_rows

    def _spy_patch(*a, **kw):
        patch_calls.append((a, kw))
        return real_patch(*a, **kw)
    monkeypatch.setattr(dar, "patch_existing_rows", _spy_patch)

    rc = await dar._run(docs, TODAY, dry_run=False, apply_status=False, skip_new_rows=True)
    assert rc == 0
    assert append_calls == []          # never called at all, not even with zero rows
    assert len(patch_calls) == 1        # the matched row's freshness stamp still landed
    from foreclosure_scraper.board_stream import iter_board_rows
    board = list(iter_board_rows(docs / "listings.json.gz"))
    assert len(board) == 1              # the brand-new row was NOT appended


def test_hud_is_permanently_excluded():
    assert "national.hud_homestore" not in dar.DEFAULT_SLUGS
    assert "national.hud_homestore" not in dar.TRACKED_SOURCES


@pytest.mark.asyncio
async def test_sc_public_index_charleston_only_never_touches_nodriver(monkeypatch):
    calls = {"curl": 0, "nodriver": 0}

    async def _fake_curl(county):
        calls["curl"] += 1
        assert county == "charleston"
        return [{"case_number": "2026CP1000001", "name": "Doe, John", "role": "Defendant",
                 "date_filed": "01/01/2026", "status": "Active"}]

    import foreclosure_scraper.scrapers.national.sc_public_index as scpi
    monkeypatch.setattr(scpi, "_curl_search_county", _fake_curl)

    async def _boom_nodriver(*a, **kw):
        calls["nodriver"] += 1
        raise AssertionError("must never invoke the stealth-browser county path")
    monkeypatch.setattr(scpi, "_nodriver_search_county", _boom_nodriver)

    listings, err = await dar._fetch_sc_public_index_charleston()
    assert err is None
    assert calls == {"curl": 1, "nodriver": 0}
    assert len(listings) == 1
    assert listings[0].county == "Charleston"


def _court(case, county="Charleston", **kw):
    return Listing(source="national.sc_public_index", source_url="https://publicindex.sccourts.org/",
                   listing_type=ListingType.LIS_PENDENS, state="SC", county=county,
                   case_number=case, **kw)


def test_a_front_page_link_is_not_an_identity():
    assert dar._sid(_court("2026CP1000001"))[1] == "key"
    assert dar._url_names_one_record("https://x.example/listing/123")
    assert dar._url_names_one_record("https://x.example/?id=5")
    assert not dar._url_names_one_record("https://publicindex.sccourts.org/")


def test_court_rows_sharing_one_link_are_never_given_another_case_number():
    """2026-12-23: 1,965 court rows in four counties were all given one fresh case's number."""
    prior = [_court("2024CP1000772"), _court("2026CP1003340"), _court("2026CP0700011", county="Beaufort")]
    fresh = [_court("2026CP1003340"), _court("2026CP1005984")]
    fresh_by_id = dar._index_fresh(fresh)
    assert len(fresh_by_id) == 2
    patches, new_rows, would_delist, _ = dar._build_patches(
        prior, fresh_by_id, apply_status=True, today="2026-12-23")
    # only the case that is in the fresh pull is patched, and with its own number
    assert set(patches) == {prior[1].dedupe_key()}
    assert patches[prior[1].dedupe_key()]["case_number"] == "2026CP1003340"
    # the case not in today's search window, and the other county's, are left alone
    assert would_delist == {}
    assert [r.case_number for r in new_rows] == ["2026CP1005984"]


def test_fresh_rows_sharing_an_identity_fall_back_to_their_own_keys():
    a = Listing(source="x.src", source_url="https://x.example/list", listing_type=ListingType.LIS_PENDENS,
                state="SC", county="Charleston", case_number="A1")
    b = a.model_copy(update={"case_number": "B2"})
    idx = dar._index_fresh([a, b])
    assert {k[1] for k in idx} == {"key"} and len(idx) == 2
    patches, new_rows, _, _ = dar._build_patches([a], idx, apply_status=False, today="2026-12-23")
    assert patches[a.dedupe_key()]["case_number"] == "A1"
    assert [r.case_number for r in new_rows] == ["B2"]


def test_same_street_line_in_another_zip_or_county_is_not_the_same_listing():
    def row(county, zip_code, url):
        return Listing(source="national.distressed", source_url=url, state="SC", county=county,
                       listing_type=ListingType.FORECLOSURE_SALE, street_address="Indian Mound Rd",
                       zip_code=zip_code)
    greenwood = row("Greenwood", "29662", "https://x.example/a")
    laurens = row("Laurens", "29692", "https://x.example/b")
    fresh = row("Laurens", "29692", "https://x.example/b-new")
    assert dar._sid(greenwood) == dar._sid(laurens)  # the street line alone cannot tell them apart
    patches, new_rows, _, _ = dar._build_patches(
        [greenwood, laurens], dar._index_fresh([fresh]), apply_status=False, today="2026-12-23")
    assert patches[laurens.dedupe_key()]["source_url"] == "https://x.example/b-new"
    assert "source_url" not in patches[greenwood.dedupe_key()]  # counted as not seen, never overwritten
    assert new_rows == []
    # a side with no zip cannot contradict: still one listing
    nozip = row("Laurens", None, "https://x.example/b")
    assert dar._same_place(nozip, fresh) and not dar._same_place(greenwood, fresh)
