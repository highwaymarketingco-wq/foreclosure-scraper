"""Marion County SC -- jail research round, final batch incl. Avery/Hertford/Clay/Pamlico/
Northampton/Marion/Fairfield (2026-12-15), closing out the jail_booking bucket. A genuinely
new vendor: a Revize-CMS "Current Inmates and Releases" sub-app, embedded via a plain iframe
behind a one-click disclaimer on the county's own site. See jail_bookings.py's own
_fetch_revize_inmates docstring for the full discovery story and the live Cloudflare-TLS-
fingerprint-vs-CAPTCHA verification (ordinary bot-fight-mode TLS fingerprinting, confirmed
live via a cold curl_cffi session -- no puzzle ever renders, no CAPTCHA-solving code invoked).

No network in these tests -- a fake curl_cffi session serves hand-built HTML/JSON matching
the real vendor's live markup (captured 2026-12-15): the list page's two back-to-back
"inmate-body" sections (Current, then Releases, sharing one overlapping id-space) and the
per-id JSON detail API's real field names (firstname/lastname/middlename/datein/statutes/...).
"""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_revize_inmates,
    _fetch_roster,
    _to_listing,
)

MARION_TARGET = "https://cms.revize.com/revize/apps/marionsc/public"
MARION = ("SC", "Marion", "revize_inmates", MARION_TARGET)


class _FakeResp:
    def __init__(self, text=None, json_data=None, status_code=200, headers=None):
        self.text = text
        self._json_data = json_data
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        if self._json_data is None:
            raise ValueError("no JSON body")
        return self._json_data


class _FakeSession:
    def __init__(self, list_html, detail_by_id, rate_limit_first_n=None,
                 retry_after="58"):
        self._list_html = list_html
        self._detail_by_id = detail_by_id
        self._rate_limit_first_n = rate_limit_first_n  # 429 the first N detail calls
        self._retry_after = retry_after
        self.gets: list[str] = []
        self._detail_call_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, timeout=None):
        self.gets.append(url)
        if url.endswith("/inmates"):
            return _FakeResp(text=self._list_html)
        self._detail_call_count += 1
        if (self._rate_limit_first_n is not None
                and self._detail_call_count <= self._rate_limit_first_n):
            return _FakeResp(
                text="<html>Too Many Requests</html>", status_code=429,
                headers={"retry-after": self._retry_after},
            )
        inmate_id = url.rsplit("/", 1)[-1]
        return _FakeResp(json_data=self._detail_by_id.get(inmate_id))


def _patch(monkeypatch, list_html, detail_by_id, rate_limit_first_n=None,
           retry_after="58"):
    import curl_cffi.requests as ccr
    fake = _FakeSession(list_html, detail_by_id, rate_limit_first_n, retry_after)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _current_row(inmate_id, name):
    return (f'<tr><td><a href="#" class="matePopover" data-target="{inmate_id}">{name}</a>'
            f'</td><td>01-000{inmate_id}</td><td>11/19/2026</td><td>MAR SHERIFF'
            f'<td>MCDC</td><td>C-POD</td><td>04A</td></tr>')


def _release_row(inmate_id, name):
    # Releases rows carry a DIFFERENT column shape (name, book date, release date,
    # prisoner#) and their own data-target anchors -- live-confirmed ids can be lower
    # OR higher than Current ones, never assume a range split.
    return (f'<tr><td><a href="#" class="matePopover" data-target="{inmate_id}">{name}</a>'
            f'</td><td>11/14/2026</td><td>11/21/2026</td><td>02-000{inmate_id}</td></tr>')


def _list_page(current_rows_html, release_rows_html):
    return (
        '<html><body>'
        '<ul><li><a href="#">Current Inmates</a></li><li><a href="#">Releases</a></li></ul>'
        '<div class="inmate-body active">'
        '<table><thead><tr><th>Inmate Name</th><th>Prisoner #</th><th>Book Date</th>'
        '<th class="oriHeader"><span>Arrest ORI</span>'
        '<div class="oriHover"><table><tbody><tr><td>1</td><td>SC0340000</td>'
        '<td>Marion CO. Sheriff\'s Department</td></tr></tbody></table></div></th>'
        '<th>Building</th><th>Block</th><th>Cell</th></tr></thead><tbody>'
        + "".join(current_rows_html) +
        '</tbody></table></div>'
        '<div class="inmate-body">'
        '<table><thead><tr><th>Inmate Name</th><th>Book Date</th><th>Release Date</th>'
        '<th>Prisoner #</th></tr></thead><tbody>'
        + "".join(release_rows_html) +
        '</tbody></table></div>'
        '</body></html>'
    )


def _detail_json(inmate_id, first, last, middle=None, datein="2026-11-19 00:00:00",
                  dob=None, age="24", race="W", sex="M", prisonerno="01-0012694",
                  statutes=None, image="mug1.jpg", arrestori="SC0340000"):
    return {
        "id": int(inmate_id), "firstname": first, "lastname": last, "middlename": middle,
        "suffix": None, "datein": datein, "dateout": None, "arrestori": arrestori,
        "agencyori": arrestori, "sex": sex, "dob": dob, "age": age, "race": race,
        "ethnicity": "U", "prisonerno": prisonerno, "building": "MCDC", "block": "C-POD",
        "cell": "04A", "image": image,
        "statutes": statutes if statutes is not None else [],
    }


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_marion_is_registered_in_national_scraper():
    assert MARION in ROSTERS


def test_rosters_carries_exactly_one_marion_entry():
    entries = [r for r in ROSTERS if r[1] == "Marion" and r[0] == "SC"]
    assert len(entries) == 1
    assert entries[0] == MARION


def test_marion_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield /
    # Newberry / Caldwell / Richmond / Halifax comments warn about: a county wired into
    # ROSTERS but never given a _to_listing source_url branch silently lands every booking
    # with source_url="".
    rec = {"last": "X", "first": "Y", "middle": None, "arrest_date": None, "charge": "",
           "docket_number": None, "booking_agency": None, "release_status": "in_custody"}
    listing = _to_listing(rec, "SC", "Marion")
    assert listing.source_url == (
        "https://www.marionsc.org/departments/detention_center/"
        "current_inmates_and_releases.php"
    )
    assert listing.source_url != ""


# ---------------------------------------------------------------------------
# _fetch_revize_inmates itself
# ---------------------------------------------------------------------------

def test_fetches_and_hydrates_a_current_inmate(monkeypatch):
    list_html = _list_page([_current_row(2, "ALLEN, KRISTOPHER")], [])
    _patch(monkeypatch, list_html, {
        "2": _detail_json(2, "KRISTOPHER", "ALLEN", middle="KALEB",
                           statutes=[{"desc": "DRUGS / MANUF., POSS. OF OTHER SUB."}]),
    })
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "ALLEN" and rec["first"] == "KRISTOPHER"
    assert rec["middle"] == "KALEB"
    assert rec["book_id"] == "01-0012694"
    assert rec["age"] == 24 and rec["dob"] is None  # no DOB published, Age only
    assert rec["race"] == "W" and rec["sex"] == "M"
    assert rec["charge"] == "DRUGS / MANUF., POSS. OF OTHER SUB."
    assert rec["agency"] == "SC0340000"
    assert rec["arrest_date"] == "2026-11-19 00:00:00"
    assert rec["mugshot_url"] == f"{MARION_TARGET}/_repo_/mug1.jpg"
    assert rec["release_status"] == "in_custody"


def test_multiple_statutes_are_joined_with_semicolons(monkeypatch):
    list_html = _list_page([_current_row(5, "SMITH, JOHN")], [])
    _patch(monkeypatch, list_html, {
        "5": _detail_json(5, "JOHN", "SMITH", statutes=[
            {"desc": "FAIL TO APPEAR"}, {"desc": "DRIVING UNDER SUSPENSION"},
        ]),
    })
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert out[0]["charge"] == "FAIL TO APPEAR; DRIVING UNDER SUSPENSION"


def test_releases_section_ids_are_excluded_even_when_numerically_lower(monkeypatch):
    # Live-confirmed real-world shape: ids are a shared auto-increment PK across BOTH
    # tables, so a Releases row's id can be lower than a Current row's -- a scoping bug
    # that only matched "the first inmate-body div" or used a numeric id range would
    # silently pull release records into the current-inmate roster.
    list_html = _list_page(
        [_current_row(50, "CURRENT, PERSON")],
        [_release_row(3, "RELEASED, PERSON")],
    )
    _patch(monkeypatch, list_html, {
        "50": _detail_json(50, "PERSON", "CURRENT"),
        "3": _detail_json(3, "PERSON", "RELEASED"),
    })
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert len(out) == 1
    assert out[0]["last"] == "CURRENT"


def test_a_missing_detail_response_is_skipped_not_crashed(monkeypatch):
    list_html = _list_page(
        [_current_row(1, "ONE, PERSON"), _current_row(2, "TWO, PERSON")], [])
    _patch(monkeypatch, list_html, {
        "1": _detail_json(1, "PERSON", "ONE"),
        # id 2 has no detail response at all (dr.json() raises -- _FakeResp with no
        # json_data raises ValueError, exercising the fetcher's own except/continue).
    })
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert len(out) == 1
    assert out[0]["last"] == "ONE"


def test_a_detail_record_missing_a_name_is_skipped_not_crashed(monkeypatch):
    list_html = _list_page([_current_row(9, "NOBODY, X")], [])
    _patch(monkeypatch, list_html, {
        "9": _detail_json(9, "", "", ),  # firstname/lastname both blank
    })
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert out == []


def test_an_empty_current_section_is_handled_gracefully(monkeypatch):
    list_html = _list_page([], [])
    _patch(monkeypatch, list_html, {})
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert out == []


def test_a_page_with_no_inmate_body_at_all_is_handled_gracefully(monkeypatch):
    _patch(monkeypatch, "<html><body>nothing here</body></html>", {})
    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    assert out == []


# ---------------------------------------------------------------------------
# HTTP 429 / Retry-After handling
#
# REAL bug found live 2026-12-15: this vendor's /api/inmate/<id> endpoint
# genuinely rate-limits (X-RateLimit-Limit/Remaining on every response, a
# real Retry-After on 429) and the first version of this fetcher treated a
# 429's non-JSON body the same as "no record", silently dropping 107 of 122
# real current inmates with no warning at all. These tests pin the fix.
# ---------------------------------------------------------------------------

def _patch_sleep_spy(monkeypatch):
    import foreclosure_scraper.scrapers.national.jail_bookings as jb
    calls: list[float] = []

    async def fake_sleep(seconds):
        calls.append(seconds)

    monkeypatch.setattr(jb.asyncio, "sleep", fake_sleep)
    return calls


def test_a_429_is_retried_after_waiting_and_the_record_is_still_captured(monkeypatch):
    sleeps = _patch_sleep_spy(monkeypatch)
    list_html = _list_page([_current_row(7, "RATE, LIMITED")], [])
    _patch(monkeypatch, list_html, {"7": _detail_json(7, "LIMITED", "RATE")},
           rate_limit_first_n=1, retry_after="58")

    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))

    assert len(out) == 1
    assert out[0]["last"] == "RATE"
    # the real Retry-After value was honored, not a made-up fixed pace
    assert 58 in sleeps


def test_retry_after_header_missing_falls_back_to_sixty_seconds(monkeypatch):
    sleeps = _patch_sleep_spy(monkeypatch)
    list_html = _list_page([_current_row(8, "NOHEADER, PERSON")], [])
    _patch(monkeypatch, list_html, {"8": _detail_json(8, "PERSON", "NOHEADER")},
           rate_limit_first_n=1, retry_after=None)

    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))

    assert len(out) == 1
    assert 60 in sleeps


def test_a_persistently_rate_limited_id_is_dropped_gracefully_not_hung_forever(monkeypatch):
    # Every attempt 429s, forever -- confirms the retry count is bounded (never an
    # infinite loop: the fake session would 429 any number of calls) and the row is
    # skipped cleanly, with the fetch as a whole still returning normally.
    sleeps = _patch_sleep_spy(monkeypatch)
    list_html = _list_page([_current_row(9, "STUCK, PERSON")], [])
    _patch(monkeypatch, list_html, {"9": _detail_json(9, "PERSON", "STUCK")},
           rate_limit_first_n=999999)

    out = asyncio.run(_fetch_revize_inmates(MARION_TARGET))

    assert out == []  # exhausted its bounded retries, dropped -- not hung, not crashed
    # a bounded number of 58s backoff waits happened (one per attempt, including the
    # first), never an unbounded/infinite number -- plus the one final 0.3s polite-
    # pacing sleep every id gets regardless of outcome.
    from foreclosure_scraper.scrapers.national.jail_bookings import (
        _REVIZE_MAX_429_RETRIES,
    )
    backoff_waits = [s for s in sleeps if s == 58]
    assert len(backoff_waits) == _REVIZE_MAX_429_RETRIES + 1
    assert sleeps.count(0.3) == 1


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    list_html = _list_page([_current_row(2, "ALLEN, KRISTOPHER")], [])
    _patch(monkeypatch, list_html, {"2": _detail_json(2, "KRISTOPHER", "ALLEN")})
    out = asyncio.run(_fetch_roster("SC", "Marion", "revize_inmates", MARION_TARGET))
    assert len(out) == 1 and out[0]["last"] == "ALLEN"


def test_to_listing_builds_the_human_facing_source_url(monkeypatch):
    list_html = _list_page([_current_row(2, "ALLEN, KRISTOPHER")], [])
    _patch(monkeypatch, list_html, {
        "2": _detail_json(2, "KRISTOPHER", "ALLEN",
                           statutes=[{"desc": "DRUGS CHARGE"}]),
    })
    recs = asyncio.run(_fetch_revize_inmates(MARION_TARGET))
    listing = _to_listing(recs[0], "SC", "Marion")
    assert listing.source_url == (
        "https://www.marionsc.org/departments/detention_center/"
        "current_inmates_and_releases.php"
    )
    assert listing.raw["jail_booking"]["charge"] == "DRUGS CHARGE"
    assert listing.raw["jail_booking"]["mugshot"] == f"{MARION_TARGET}/_repo_/mug1.jpg"
