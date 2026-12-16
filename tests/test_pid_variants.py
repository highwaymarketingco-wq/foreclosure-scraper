"""_pid_variants() (enrichment_owner_mailing.py) — regression guard for the 2026-12-16 fix.

CONFIRMED BUG (live-verified against two real Buncombe board rows, see the
function's own docstring): the suffix-stripping regex only stripped exactly 3
trailing zeros after a separator, built from Union's one sample
('104-00-00-015 000'). Buncombe's board parcel_id fuses a LONGER all-zero
card/unit placeholder onto the last dash-group ('9696-02-7803-00000', 5
zeros), which the old regex silently ignored, and no existing candidate ever
combined "drop the placeholder group" with "strip the remaining separators" —
the live tax_relief layer's `pin` field needs exactly that combination
('9696027803'). This starved backfill_buncombe_tax_relief.py of its entire
yield (0 of ~2,786 expected).

Each already-working county format gets its own case here so a future change
to this shared helper cannot silently regress one of them while fixing
another — Pickens/Oconee/Transylvania/Union are the formats the function's
own docstring documents as depended-upon, plus Carteret's shape (no separator
at all), which this fix deliberately does NOT touch (see "NOT a fix for
Carteret" in the function's docstring: that county's separate 2026-12-09
owner_mailing regression was live-verified to be a different, still-unknown
bug — its raw board parcel_id already matches the live PIN15 field verbatim).
"""
from __future__ import annotations

import pytest

from foreclosure_scraper.enrichment_owner_mailing import _pid_variants


@pytest.mark.parametrize("parcel_id,must_include", [
    # Buncombe tax_relief, the bug this fix was written for. Both rows and
    # their expected `pin` values are live-verified against the real
    # Property_2025/FeatureServer/0 layer (exact owner-name match), not
    # hypothetical: 9696-02-7803-00000 -> ATKIN ANTONY JUDE,
    # 0646-44-1256-00000 -> VESS THEODORE M;VESS DENISE M.
    ("9696-02-7803-00000", "9696027803"),
    ("0646-44-1256-00000", "0646441256"),
    # Union: the ORIGINAL case the old exactly-3-zeros regex was built for.
    # Must still produce the dashed, suffix-stripped form.
    ("104-00-00-015 000", "104-00-00-015"),
    # Transylvania: also an exactly-3-zeros-after-a-dash case (unlike
    # Union's space separator). Already handled by the old regex; must stay
    # handled by the generalized one.
    ("9506-68-2123-000", "9506-68-2123"),
    # Pickens: dashed TMS with NO trailing all-zero group at all. Nothing
    # about the suffix-strip should fire; the raw dashed form must survive.
    ("5038-08-97-3519", "5038-08-97-3519"),
    # Oconee: same shape as Pickens (no zero-group suffix), different county.
    ("120-01-01-028", "120-01-01-028"),
])
def test_known_working_format_still_resolves(parcel_id, must_include):
    assert must_include in _pid_variants(parcel_id)


def test_buncombe_gets_the_combined_candidate_not_just_the_dashed_one():
    """The dashed, suffix-stripped intermediate alone is not enough -- the live
    layer's `pin` field has neither dashes nor the placeholder group. Guards
    against a future edit that re-adds the suffix-strip without also chaining
    the full alnum-strip onto it (the exact shape of the original bug)."""
    v = _pid_variants("9696-02-7803-00000")
    assert "9696027803" in v
    # the old, always-empty candidates must still be present too (nothing here
    # is about to start *removing* a previously-tried candidate)
    assert "9696-02-7803-00000" in v
    assert "969602780300000" in v


def test_pickens_and_oconee_variant_count_is_unchanged():
    """No trailing all-zero group -> exactly 2 candidates (raw + fully
    stripped), same as before this fix. A regression here would mean the new
    suffix logic started firing on formats it has no business touching."""
    assert _pid_variants("5038-08-97-3519") == ["5038-08-97-3519", "503808973519"]
    assert _pid_variants("120-01-01-028") == ["120-01-01-028", "1200101028"]


def test_carteret_shape_is_not_touched_by_this_fix():
    """Carteret's board parcel_id has NO separator before its trailing zeros
    at all ('634603235674000', pure digits) -- live-verified the RAW
    candidate already matches Carteret's PIN15 field exactly (exact owner-name
    match on a real board row: BASS BRANDON). Neither the old nor the new
    suffix regex requires anything of this shape, so the candidate list must
    stay exactly one entry; a change that started "fixing" this case too
    would be solving a problem that live data proves does not exist here."""
    assert _pid_variants("634603235674000") == ["634603235674000"]


def test_empty_and_none_parcel_id():
    assert _pid_variants(None) == []
    assert _pid_variants("") == []
    assert _pid_variants("  ") == []
