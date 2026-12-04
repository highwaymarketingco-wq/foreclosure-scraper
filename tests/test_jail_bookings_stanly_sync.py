"""ROSTER SYNC 2026-12-03 (jail research round 4): NC Stanly, riding the SAME
"TheSheriffApp.com" / OCV platform vendor ("sheriffapp_ocv") already proven for SC
Florence in both national.jail_bookings.ROSTERS and enrichment_jail_bookings.ROSTERS.

The old p2c.stanlycountync.gov CentralSquare P2C tenant is dead (Cloudflare 521,
decommissioned); the Sheriff migrated to this standalone OCV build at
https://www.stanlysheriff.us/inmatelist. Independently live-verified 2026-12-03 (not
just trusted from the research report): the same RSC:1 flight-stream technique
returns 112 real in-custody records, 112/112 unique real Inmate IDs, and an exact
cross-check against the research report's own named sample (HAYMAN, DOROTHY
ELIZABETH, Inmate ID 10013652, age 49, race W).

Unlike Craven's zero-parsing-code sync, this county's own content HTML uses
"Gender"/"Booked Date" labels instead of Florence's "Sex"/"Booking Date", and the
"Booked Date" value itself carries a trailing zone abbreviation ("... 21:32:00 EST")
that the original _sheriffapp_ocv_booking_date_iso regex rejected outright. Both
_parse_sheriffapp_ocv_entry and _sheriffapp_ocv_booking_date_iso were widened with a
same-value-family fallback (original labels/shape tried FIRST, so Florence's existing
output is provably unchanged) rather than building a second vendor. This county's feed
also carries no per-charge "Description:" line at all (`chargeArray` on the raw entry
is only a column-header template, never populated) -- charge legitimately stays empty,
a site-side gap, not a parse failure.

No network in these tests -- the vendor fetcher is monkeypatched at the name
enrichment_jail_bookings imported it under (sync tests), and the widened parser
helpers are exercised directly with hand-built RSC entry/content fixtures (parser
tests), same conventions as the other ROSTER SYNC / vendor test files.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper
from foreclosure_scraper.scrapers.national.jail_bookings import (
    _parse_sheriffapp_ocv_entry,
    _sheriffapp_ocv_booking_date_iso,
)

STANLY_TARGET = "https://www.stanlysheriff.us/inmatelist"
STANLY = ("NC", "Stanly", "sheriffapp_ocv", STANLY_TARGET)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_stanly_is_registered_in_national_scraper():
    assert STANLY in scraper.ROSTERS


def test_stanly_is_also_registered_in_enrichment():
    assert STANLY in ej.ROSTERS


def test_stanly_shares_the_sheriffapp_ocv_vendor_not_a_new_one():
    ocv_entries = {(s, c): t for s, c, v, t in scraper.ROSTERS if v == "sheriffapp_ocv"}
    assert ocv_entries[("SC", "Florence")] == "https://www.fcso.org/inmatesearchfeed"
    assert ocv_entries[("NC", "Stanly")] == STANLY_TARGET
    # Same vendor slug was already dispatched before this sync (Florence) -- no new
    # fetcher/dispatch code needed for Stanly itself.
    assert any(v == "sheriffapp_ocv" and c != "Stanly" for _s, c, v, _t in scraper.ROSTERS)
    assert any(v == "sheriffapp_ocv" and c != "Stanly" for _s, c, v, _t in ej.ROSTERS)


def test_stanly_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield
    # comments warn about: a county wired into ROSTERS but never given a _to_listing
    # source_url branch silently lands every booking with source_url="".
    rec = {"book_id": "999", "last": "X", "first": "Y", "middle": None, "age": None,
           "race": None, "sex": None, "arrest_date": None, "charge": "",
           "other_charges": None, "release_status": "in_custody",
           "booking_agency": None, "mugshot_url": None}
    listing = scraper._to_listing(rec, "NC", "Stanly")
    assert listing.source_url == STANLY_TARGET


# ---------------------------------------------------------------------------
# Parser widening: _sheriffapp_ocv_booking_date_iso
# ---------------------------------------------------------------------------

def test_booking_date_iso_florence_style_unchanged():
    # Florence's original zone-less shape must still parse exactly as before.
    assert _sheriffapp_ocv_booking_date_iso("11/05/2026 10:31:00") == "2026-11-05 10:31:00"


def test_booking_date_iso_stanly_style_with_trailing_zone():
    # Stanly's "Booked Date" value carries a trailing zone abbreviation the original
    # regex rejected outright (fell through to `return raw` unchanged, then failed
    # every _parse_date() format too).
    assert _sheriffapp_ocv_booking_date_iso("12/03/2026 21:32:00 EST") == "2026-12-03 21:32:00"


def test_booking_date_iso_tolerates_edt_too():
    assert _sheriffapp_ocv_booking_date_iso("07/04/2026 09:05:00 EDT") == "2026-07-04 09:05:00"


def test_booking_date_iso_still_passes_through_unparseable_garbage():
    assert _sheriffapp_ocv_booking_date_iso("not a date") == "not a date"


def test_booking_date_iso_none_stays_none():
    assert _sheriffapp_ocv_booking_date_iso(None) is None


# ---------------------------------------------------------------------------
# Parser widening: _parse_sheriffapp_ocv_entry (Sex/Gender, Booking/Booked Date)
# ---------------------------------------------------------------------------

def _entry(title: str, content: str, images=None):
    return {"title": title, "content": content, "images": images or []}


def test_florence_style_sex_and_booking_date_labels_still_work():
    # Regression: Florence's own original "Sex"/"Booking Date" labels, with a real
    # "Description:"/"Charge Status:"/"Arresting Agency:" charge block, must parse
    # exactly as they did before this county's widening.
    content = (
        "<p><br /><b>Record Details:</b><br />Inmate ID: 49272<br />"
        "Sex: M<br />Race: B<br />Age: 31<br /><br />"
        "<b>Custody Details:</b><br />Booking Date: 11/05/2026 10:31:00<br />"
        "Status: In Custody<br /><br /><b>Charges:</b><br />"
        "Description: BREACH OF PEACE<br />Charge Status: PENDING<br />"
        "Arresting Agency: FLORENCE City - SC0210100<br /></p>"
    )
    rec = _parse_sheriffapp_ocv_entry(
        _entry("CANNON, TEYON RAJAE DEQUAN", content), {})
    assert rec["book_id"] == "49272"
    assert rec["sex"] == "M"
    assert rec["race"] == "B"
    assert rec["arrest_date"] == "2026-11-05 10:31:00"
    assert rec["charge"] == "BREACH OF PEACE"
    assert rec["booking_agency"] == "FLORENCE City - SC0210100"
    assert rec["release_status"] == "in_custody"


def test_stanly_style_gender_and_booked_date_labels_now_populate():
    # Real shape captured live 2026-12-03 from stanlysheriff.us/inmatelist (HIGGINS,
    # COREY ALLEN, Inmate ID 10030199) -- "Gender" not "Sex", "Booked Date" not
    # "Booking Date", trailing " EST", and no Description/charge block at all.
    content = (
        "<p><br /><b>Record Details:</b><br />Inmate ID: 10030199<br />"
        "Height: 5 ft 09in(s)<br />Weight: 155 lbs<br />Gender: M<br />"
        "Race: W<br />Age: 36<br />Eye Color: Currently Unavailable<br />"
        "Hair Color: BRO<br /><br /><b>Custody Details:</b><br />"
        "Booked Date: 12/03/2026 21:32:00 EST<br /></p>"
    )
    rec = _parse_sheriffapp_ocv_entry(
        _entry("HIGGINS, COREY ALLEN", content), {})
    assert rec["book_id"] == "10030199"
    assert rec["last"] == "HIGGINS" and rec["first"] == "COREY"
    assert rec["age"] == "36"
    assert rec["race"] == "W"
    assert rec["sex"] == "M"  # via the new Gender fallback
    assert rec["arrest_date"] == "2026-12-03 21:32:00"  # via the new Booked Date fallback
    # Genuine site-side gap, not a parse bug: no charge data in this feed at all.
    assert rec["charge"] == ""
    assert rec["booking_agency"] is None


def test_explicit_sex_label_wins_over_gender_when_both_present():
    # Defensive: if a future site ever carries both labels, the original "Sex" key
    # still takes priority over the new "Gender" fallback.
    content = "Sex: F<br />Gender: M<br />"
    rec = _parse_sheriffapp_ocv_entry(_entry("DOE, JANE", content), {})
    assert rec["sex"] == "F"


# ---------------------------------------------------------------------------
# End-to-end enrichment match (mocked fetcher, no network)
# ---------------------------------------------------------------------------

def _stanly_rec(**overrides):
    # _fetch_sheriffapp_ocv's own already-parsed return shape (book_id/last/first/
    # middle/age/race/sex/arrest_date/charge/other_charges/release_status/
    # booking_agency/mugshot_url), matching the live-captured HAYMAN sample.
    rec = {"book_id": "10013652", "last": "HAYMAN", "first": "DOROTHY",
           "middle": "ELIZABETH", "age": "49", "race": "W", "sex": "F",
           "arrest_date": "2026-12-01 14:53:00", "charge": "",
           "other_charges": None, "release_status": "in_custody",
           "booking_agency": None,
           "mugshot_url": "https://image.vineserv.appriss.com/1/images/x/jpeg"}
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_stanly_match_sets_jail_booking_via_shared_sheriffapp_ocv_vendor(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_sheriffapp_ocv(target):
        calls.append(target)
        return [_stanly_rec()]

    monkeypatch.setattr(ej, "_fetch_sheriffapp_ocv", fake_fetch_sheriffapp_ocv)

    li = _lead("NC", "Stanly", "HAYMAN DOROTHY")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [STANLY_TARGET]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Stanly" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "DOROTHY HAYMAN"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_stanly(monkeypatch):
    async def fake_fetch_sheriffapp_ocv(target):
        return [_stanly_rec()]

    monkeypatch.setattr(ej, "_fetch_sheriffapp_ocv", fake_fetch_sheriffapp_ocv)

    other = _lead("NC", "Stanly", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
