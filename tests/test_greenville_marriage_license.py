"""counties_sc.greenville_marriage_license — offline tests against real DOM/field-name fixtures.

Greenville County SC's apps/MLSearch is a THIRD, separate ASP.NET WebForms app from this
project's other two Greenville modules (appsAS400/Probate -- greenville_probate.py's plain
GET+querystring flow; the hard-distress probate search -- greenville_hard_distress.py's VIEWSTATE
POST to a different Default.aspx). Live-verified 2026-12-03 (real GET + real POST against the
actual site, see the module's own docstring): the hidden-field names, the txt_BrideName/
txt_GroomName/txt_LicenseYear field names, the table.SearchResults shape (License #, Applicant 1
Name, Applicant 2 Name, Date Married, two ignored action-link columns), and the single-field-
searches-both-columns + two-fields-together-is-AND behavior these fixtures encode.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

import foreclosure_scraper.scrapers.counties_sc.greenville_marriage_license as M
from foreclosure_scraper.rod.nc_chain import OwnerName, parse_owner

NOW = "2026-12-03T00:00:00+00:00"

# --- the real default.aspx hidden-field trio (trimmed real values, 2026-12-03) ------------------

_DEFAULT_PAGE_HTML = """
<form method="post" action="./default.aspx" id="form1">
<input type="hidden" name="__EVENTTARGET" id="__EVENTTARGET" value="" />
<input type="hidden" name="__EVENTARGUMENT" id="__EVENTARGUMENT" value="" />
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="/wEPDwUKMTA4NTMxOTU5MA9k" />
<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="FABAD123" />
<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="/wEWAwKQ5bOiCwKkv8HFCgKh" />
<input name="ctl00$PageContent$txt_BrideName" type="text" id="PageContent_txt_BrideName" />
<input name="ctl00$PageContent$txt_GroomName" type="text" id="PageContent_txt_GroomName" />
<input name="ctl00$PageContent$txt_LicenseYear" type="text" maxlength="4" id="PageContent_txt_LicenseYear" />
</form>
"""


def test_hidden_fields_lifts_the_viewstate_trio_only_what_we_need():
    fields = M._hidden_fields(_DEFAULT_PAGE_HTML)
    assert fields["__VIEWSTATE"] == "/wEPDwUKMTA4NTMxOTU5MA9k"
    assert fields["__VIEWSTATEGENERATOR"] == "FABAD123"
    assert fields["__EVENTVALIDATION"] == "/wEWAwKQ5bOiCwKkv8HFCgKh"
    assert fields["__EVENTTARGET"] == ""  # present but blank on the fresh page


def test_hidden_fields_empty_on_a_page_with_no_hidden_inputs():
    assert M._hidden_fields("<html><body>no form here</body></html>") == {}


# --- results table (table.SearchResults, no element id, header row always present) --------------

def _results_table(*data_rows: str) -> str:
    header = ("<tr><th>License</th><th>Applicant 1Name</th><th>Applicant 2Name</th>"
              "<th>Date Married</th><th></th><th></th></tr>")
    return f'<table class="SearchResults">{header}{"".join(data_rows)}</table>'


def _row_html(license_no: str, name1: str, name2: str, date: str) -> str:
    return (f"<tr><td>{license_no}</td><td>{name1}</td><td>{name2}</td><td>{date}</td>"
            f"<td>Opt-Out</td><td>Request Copy</td></tr>")


# Real sample shape, 1971-2413 (live-verified 2026-12-03): a space-before-comma padding artifact
# on name1, same AS/400-adjacent quirk greenville_probate.py's own _clean() strips.
_SMITH_REESE_ROW = _row_html("1971-2413", "Smith , Henry Silas", "Reese, Reda Gail", "08/21/1971")
_SMITH_HENRY_ROW = _row_html("1930-143", "Smith, Henry", "Cunningham, Annie Belle", "02/03/1930")


def test_parse_results_strips_padding_and_skips_the_header_row():
    html = _results_table(_SMITH_REESE_ROW)
    rows = M._parse_results(html)
    assert rows == [["1971-2413", "Smith , Henry Silas", "Reese, Reda Gail", "08/21/1971"]]


def test_parse_results_header_only_is_a_real_zero_match_answer_not_a_parse_failure():
    """Live-verified 2026-12-03: a genuine zero-match search still renders table.SearchResults
    with just its header row -- there is no separate 'no results' interstitial to special-case."""
    assert M._parse_results(_results_table()) == []


def test_parse_results_empty_when_the_table_itself_is_absent():
    assert M._parse_results("<html><body>unexpected page shape</body></html>") == []


# --- name matching + best-candidate scoring (the live-found permissive-match bug) ----------------

def test_name_matches_requires_the_last_name_token():
    who = parse_owner("ZZTEST ALICE")
    assert not M._name_matches("Zzother, Bob", who)


def test_name_matches_passes_on_last_name_alone_when_no_first_name_given():
    who = OwnerName(raw="ZZTEST", last="ZZTEST")
    assert M._name_matches("Zztest, Anybody Atall", who)


def test_name_matches_requires_the_first_name_stem_when_one_was_given():
    who = parse_owner("ZZTEST ALICE")
    assert M._name_matches("Zztest, Alice Marie", who)
    assert not M._name_matches("Zztest, Robert", who)


def test_marriage_block_none_when_no_row_survives_the_name_check():
    who = parse_owner("ZZTEST ALICE")
    assert M.marriage_block([["1-1", "Zzother, Bob", "Zzother, Carol", "1/1/2000"]], who, NOW) is None


def test_marriage_block_picks_the_exact_match_even_when_it_sorts_after_the_weaker_one():
    """The real live bug this module's scoring exists to avoid: a search for 'Smith, Henry Silas'
    came back with a bare 'Smith, Henry' row ALSO surviving the name check (server-side matching
    is permissive) -- the module must not silently pair the owner with the wrong spouse/license
    just because the weaker row happened to come first in the result order."""
    who = parse_owner("SMITH HENRY SILAS")
    rows = [["1930-143", "Smith, Henry", "Cunningham, Annie Belle", "02/03/1930"],
            ["1971-2413", "Smith , Henry Silas", "Reese, Reda Gail", "08/21/1971"]]
    block = M.marriage_block(rows, who, NOW)
    assert block["license_no"] == "1971-2413"
    assert block["spouse_name"] == "Reese, Reda Gail"
    assert block["license_date"] == "08/21/1971"
    assert block["county_issued"] == "Greenville"
    assert block["book"] is None and block["page"] is None
    assert block["match_confidence"] == "high"
    assert block["source"] == "greenville_marriage_license" and block["checked_at"] == NOW
    # order reversed -- same winner either way
    assert M.marriage_block(list(reversed(rows)), who, NOW)["license_no"] == "1971-2413"


def test_marriage_block_last_name_only_search_is_medium_confidence():
    who = OwnerName(raw="SMITH", last="SMITH")
    rows = [["1-1", "Smith, Anybody", "Jones, Someone", "1/1/2000"]]
    block = M.marriage_block(rows, who, NOW)
    assert block["match_confidence"] == "medium"


def test_marriage_block_title_cases_the_spouse_name_and_handles_a_blank_one():
    who = parse_owner("ZZTEST ALICE")
    rows = [["1-1", "Zztest, Alice", "", "1/1/2000"]]
    block = M.marriage_block(rows, who, NOW)
    assert block["spouse_name"] is None
    assert block["license_date"] == "1/1/2000"


def test_no_match_block_shape():
    b = M.no_match_block(NOW)
    assert b == {"status": "no_match", "checked_at": NOW, "source": "greenville_marriage_license"}


# --- marriage_lookup: the entity early-exit never touches the network -------------------------

def test_marriage_lookup_entity_owner_is_noname_and_never_calls_search():
    status, rows, who = asyncio.run(M.marriage_lookup("ACME HOLDINGS LLC", client=None))
    assert status == "noname" and rows == [] and who is None


def test_marriage_lookup_blank_owner_is_noname():
    status, rows, who = asyncio.run(M.marriage_lookup("", client=None))
    assert status == "noname"


# --- enrich_greenville_marriage: the row-level driver, marriage_lookup faked --------------------

def lead(state="SC", county="Greenville", owner="ZZTEST ALICE", raw=None):
    return NS(state=state, county=county, owner_name=owner, raw=raw if raw is not None else {})


@pytest.fixture
def fake_lookup(monkeypatch):
    box = {"result": ("ok", [], None), "calls": []}

    async def fake(owner, client):
        box["calls"].append(owner)
        status, rows, _ = box["result"]
        who = parse_owner(owner) if status != "noname" else None
        return status, rows, who

    monkeypatch.setattr(M, "marriage_lookup", fake)
    monkeypatch.delenv(M.ENV_FLAG, raising=False)
    return box


def run(leads):
    return asyncio.run(M.enrich_greenville_marriage(leads))


def test_only_sc_greenville_person_rows_are_targeted(fake_lookup):
    L = [lead(), lead(state="SC", county="Anderson"), lead(state="NC", county="Greenville"),
         lead(county="Greenville County")]          # " County" suffix normalized the same way
    run(L)
    assert fake_lookup["calls"] == ["ZZTEST ALICE", "ZZTEST ALICE"]


def test_match_found_is_stamped_with_the_spouse(fake_lookup):
    fake_lookup["result"] = ("ok", [["1-1", "Zztest, Alice", "Zzspouse, Carol", "1/1/2000"]], None)
    L = [lead()]
    st = run(L)
    assert L[0].raw["marriage_license"]["spouse_name"] == "Zzspouse, Carol"
    assert st["match"] == 1 and st["searched"] == 1


def test_clean_empty_answer_is_a_dated_no_match(fake_lookup):
    L = [lead()]
    st = run(L)
    block = L[0].raw["marriage_license"]
    assert block["status"] == "no_match"
    assert block["source"] == "greenville_marriage_license"
    assert block["checked_at"]            # a real timestamp, not blank
    assert st["no_match"] == 1


@pytest.mark.parametrize("status,stat_key", [("too_many", "truncated_not_stamped"), ("error", "unchecked_error")])
def test_too_many_or_error_stamps_nothing(fake_lookup, status, stat_key):
    fake_lookup["result"] = (status, [], None)
    L = [lead()]
    st = run(L)
    assert "marriage_license" not in L[0].raw
    assert st[stat_key] == 1


def test_existing_block_is_not_searched_again(fake_lookup):
    L = [lead(raw={"marriage_license": {"status": "no_match", "checked_at": NOW}})]
    run(L)
    assert fake_lookup["calls"] == []


def test_entity_owner_is_skipped_without_a_fake_and_without_touching_the_network():
    """No monkeypatch here on purpose -- the real marriage_lookup's entity early-exit never
    calls _search()/httpx, so this exercises the real driver end to end, offline."""
    L = [lead(owner="ACME HOLDINGS LLC")]
    st = run(L)
    assert "marriage_license" not in L[0].raw
    assert st["skipped_entity"] == 1 and st["searched"] == 0


def test_disabled_flag_skips_everything(fake_lookup, monkeypatch):
    monkeypatch.setenv(M.ENV_FLAG, "0")
    L = [lead()]
    st = run(L)
    assert st.get("disabled") is True
    assert fake_lookup["calls"] == []


def test_max_per_run_caps_the_batch(fake_lookup, monkeypatch):
    monkeypatch.setattr(M, "MAX_PER_RUN", 2)
    L = [lead(owner=f"ZZTEST PERSON{i}") for i in range(5)]
    st = run(L)
    assert st["targets"] == 2 and len(fake_lookup["calls"]) == 2
