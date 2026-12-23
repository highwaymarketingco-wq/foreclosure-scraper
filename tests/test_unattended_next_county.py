"""Tests for the unattended comps loop's county picker, specifically the
stale-done reclaim rule added 2026-12-22 after Columbus/Burke/Cleveland NC
each silently reaccumulated thousands of missing rows (from a fresh bulk
import) while permanently excluded as "done" from an earlier, much smaller
backlog the same day."""
import sys

sys.path.insert(0, "scripts")
import _unattended_next_county as N  # noqa: E402


def test_small_old_residual_is_not_stale_done():
    """A county's normal, permanent identity-collision floor: small and/or
    not concentrated on today -- must stay excluded, not be reconsidered
    forever."""
    assert N.is_stale_done(missing_count=101, missing_today_count=0) is False
    assert N.is_stale_done(missing_count=4753, missing_today_count=0) is False


def test_large_fresh_backlog_is_stale_done():
    """A done county that just received a large bulk import (mostly dated
    today) must be reclaimed -- this is the exact Columbus NC shape
    (missing=8890, nearly all dated today)."""
    assert N.is_stale_done(missing_count=8890, missing_today_count=8754) is True


def test_large_but_mostly_old_backlog_is_not_stale_done():
    """A large residual that is NOT concentrated on today is a real floor
    (e.g. Catawba's bulk-PDF identity collision), not a fresh reimport --
    must not be reclaimed, or the loop would waste cycles on it forever."""
    assert N.is_stale_done(missing_count=4753, missing_today_count=10) is False


def test_exactly_at_the_missing_floor_is_not_stale_done():
    """Below the minimum-missing floor, never reclaim regardless of how
    fresh the rows are -- a small residual freshly touched by an unrelated
    patch is not evidence of a reimport."""
    assert N.is_stale_done(missing_count=999, missing_today_count=999) is False


def test_pick_next_county_reclaims_a_stale_done_county(monkeypatch, tmp_path):
    """End-to-end: a done county with a fresh, large backlog is reclaimed
    and chosen over a smaller genuinely-undone county; a done county with an
    old small residual stays excluded."""

    def fake_rows(board_path, keys=()):
        rows = [
            # Columbus: done earlier today on a small backlog, then a huge
            # fresh reimport landed -- must be reclaimed.
            *[
                {"state": "NC", "county": "Columbus", "raw": {}, "first_seen": "2026-12-22T00:00:00",
                 "street_address": "1 MAIN ST"}
                for _ in range(2000)
            ],
            # Hyde: done, with an old, permanent residual -- must stay done.
            *[
                {"state": "NC", "county": "Hyde", "raw": {}, "first_seen": "2026-10-06T00:00:00",
                 "street_address": "2 MAIN ST"}
                for _ in range(1300)
            ],
            # Durham: never done, small backlog -- eligible but smaller
            # than Columbus's reclaimed backlog.
            *[
                {"state": "NC", "county": "Durham", "raw": {}, "first_seen": "2026-12-01T00:00:00",
                 "street_address": "3 MAIN ST"}
                for _ in range(50)
            ],
        ]
        for r in rows:
            yield r

    monkeypatch.setattr(N, "iter_board_rows_with_detail", fake_rows)

    done_path = tmp_path / "done.txt"
    done_path.write_text("NC,Columbus\nNC,Hyde\n")

    next_county, stale_done = N.pick_next_county(
        str(done_path), board_path="unused", today="2026-12-22"
    )

    assert next_county == "Columbus:NC"
    assert ("NC", "Columbus") in stale_done
    assert ("NC", "Hyde") not in stale_done


def test_pick_next_county_never_reclaims_a_county_whose_backlog_is_all_not_applicable(
        monkeypatch, tmp_path):
    """2026-12-22: a county whose entire "missing comps" count is rows that can never
    get a real comp (personal-property bills, bad-address rows) must not be treated as a
    fresh backlog -- otherwise the loop reclaims it every single pass and never advances
    to a county with real work (found live: Columbus NC stuck in a reclaim-and-stall loop
    for 5+ cycles, 5,416 missing, 0 real candidates, all personal-property-bill or
    bad-address rows dated today)."""

    def fake_rows(board_path, keys=()):
        rows = [
            # Columbus: 2000 "missing" rows, but ALL not-applicable (half
            # personal-property bills, half no street_address) -- must never
            # be reclaimed, despite looking huge and fresh by date alone.
            *[
                {"state": "NC", "county": "Columbus",
                 "raw": {"board_category": "personal_property_bill"},
                 "first_seen": "2026-12-22T00:00:00", "street_address": "1 MAIN ST"}
                for _ in range(1000)
            ],
            *[
                {"state": "NC", "county": "Columbus", "raw": {},
                 "first_seen": "2026-12-22T00:00:00", "street_address": None}
                for _ in range(1000)
            ],
            # Durham: never done, small but REAL backlog -- must be picked
            # instead, even though it is numerically much smaller.
            *[
                {"state": "NC", "county": "Durham", "raw": {},
                 "first_seen": "2026-12-01T00:00:00", "street_address": "3 MAIN ST"}
                for _ in range(50)
            ],
        ]
        for r in rows:
            yield r

    monkeypatch.setattr(N, "iter_board_rows_with_detail", fake_rows)

    done_path = tmp_path / "done.txt"
    done_path.write_text("NC,Columbus\n")

    next_county, stale_done = N.pick_next_county(
        str(done_path), board_path="unused", today="2026-12-22"
    )

    assert next_county == "Durham:NC"
    assert ("NC", "Columbus") not in stale_done
