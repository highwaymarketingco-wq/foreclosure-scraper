"""counties_sc.richland_marriage_license — offline tests against real DOM/field-name fixtures.

Richland County SC's MarriageLicenseCertifiedCopy is a SEPARATE app from
greenville_marriage_license.py's apps/MLSearch -- a different county, a different vendor-built
WebForms app, and a different search SHAPE: this one only confirms a marriage when both parties'
full names are already known, it can never discover an unknown spouse. Live-verified 2026-12-03
(real GET + two real POSTs against the actual site, see the module's own docstring): the seven
hidden-field names, the txtNameFirstA/txtNameLastA/txtNameFirstB/txtNameLastB/btnContinue field
names, the single MainContent_lblError span that carries BOTH a field-validation message AND the
real "<N> licenses found for names entered." result, and the real "0 licenses found" response to a
deliberately mismatched name pair (the live negative test this module's whole existence rests on).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

import foreclosure_scraper.scrapers.counties_sc.richland_marriage_license as M
from foreclosure_scraper.rod.nc_chain import OwnerName, parse_owner

NOW = "2026-12-03T00:00:00+00:00"

# --- the real default.aspx hidden-field septet (trimmed real values, 2026-12-03) ----------------

_DEFAULT_PAGE_HTML = """
<form method="post" action="./default.aspx" id="ctl01" enctype="multipart/form-data">
<input type="hidden" name="__LASTFOCUS" id="__LASTFOCUS" value="" />
<input type="hidden" name="__EVENTTARGET" id="__EVENTTARGET" value="" />
<input type="hidden" name="__EVENTARGUMENT" id="__EVENTARGUMENT" value="" />
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="VC4y7AVCpZyFx6EPvTktlJ24zVkx1bTc" />
<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="CDF33631" />
<input type="hidden" name="__VIEWSTATEENCRYPTED" id="__VIEWSTATEENCRYPTED" value="" />
<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="0lKyMYKE2PhM8ex/+BC7" />
<input name="ctl00$MainContent$txtNameFirstA" type="text" maxlength="20" id="MainContent_txtNameFirstA" />
<input name="ctl00$MainContent$txtNameLastA" type="text" maxlength="20" id="MainContent_txtNameLastA" />
<input name="ctl00$MainContent$txtNameFirstB" type="text" maxlength="20" id="MainContent_txtNameFirstB" />
<input name="ctl00$MainContent$txtNameLastB" type="text" maxlength="20" id="MainContent_txtNameLastB" />
<input type="submit" name="ctl00$MainContent$btnContinue" value="Continue" id="MainContent_btnContinue" />
</form>
"""


def test_hidden_fields_lifts_all_seven_state_fields():
    fields = M._hidden_fields(_DEFAULT_PAGE_HTML)
    assert fields["__VIEWSTATE"] == "VC4y7AVCpZyFx6EPvTktlJ24zVkx1bTc"
    assert fields["__VIEWSTATEGENERATOR"] == "CDF33631"
    assert fields["__VIEWSTATEENCRYPTED"] == ""  # present but empty, unlike Greenville (no such field)
    assert fields["__EVENTVALIDATION"] == "0lKyMYKE2PhM8ex/+BC7"
    assert fields["__LASTFOCUS"] == ""
    assert fields["__EVENTTARGET"] == ""
    assert fields["__EVENTARGUMENT"] == ""


def test_hidden_fields_empty_on_a_page_with_no_hidden_inputs():
    assert M._hidden_fields("<html><body>no form here</body></html>") == {}


# --- MainContent_lblError: the one span carrying BOTH validation errors AND the real result -----

# Real page fragment, 2026-12-03: a deliberately mismatched test pair (Party A "John Smith" /
# Party B "Mary Smith", a combination that does not name a real married couple on file) returned
# this live, dynamic zero-result answer -- not a blind payment funnel. This is the exact negative
# test the module's whole reason to exist rests on (see module docstring point 4).
_ZERO_RESULT_HTML = (
    '<div class="divText">'
    '<span id="MainContent_lblError" class="error">0 licenses found for names entered.</span>'
    "</div>"
)

# Real page fragment, 2026-12-03: a last-name-only probe (first names left blank) proved all four
# fields are server-side REQUIRED, not merely client-validated (module docstring point 3).
_VALIDATION_ERROR_HTML = (
    '<div class="divText">'
    '<span id="MainContent_lblError" class="error">Party A first name is required.</span>'
    "</div>"
)


def test_result_message_reads_the_zero_result_span():
    assert M._result_message(_ZERO_RESULT_HTML) == "0 licenses found for names entered."


def test_result_message_reads_the_validation_error_span():
    assert M._result_message(_VALIDATION_ERROR_HTML) == "Party A first name is required."


def test_result_message_none_when_the_span_is_absent():
    assert M._result_message("<html><body>unexpected page shape</body></html>") is None


def test_count_rx_parses_a_real_mismatched_search_as_zero_not_a_false_positive():
    """The deliberate negative test (module docstring point 4): a mismatched real pair must parse
    as a genuine, confident ZERO -- never silently treated as 'unknown' or, worse, a match."""
    msg = M._result_message(_ZERO_RESULT_HTML)
    m = M._COUNT_RX.match(msg)
    assert m is not None and int(m.group(1)) == 0


def test_count_rx_does_not_match_a_validation_message():
    """A validation error ('... is required.') must NOT be mistaken for a '0 licenses found'
    answer -- it means OUR request was malformed, not that Richland searched and found nothing."""
    msg = M._result_message(_VALIDATION_ERROR_HTML)
    assert M._COUNT_RX.match(msg) is None


def test_count_rx_parses_a_positive_count():
    assert M._COUNT_RX.match("2 licenses found for names entered.").group(1) == "2"
    assert M._COUNT_RX.match("1 license found for names entered.").group(1) == "1"


# --- _two_owners: the dual-name gate (never attempts a search without two full person names) ----
#
# Several of these fixtures are REAL Richland owner_name strings, read live and read-only via
# board_stream.iter_board_rows while building this module (2026-12-03) -- the naive first version
# of _two_owners/_second_owner (parsing each split segment as a fully independent name) mis-parsed
# the clear majority of these backwards; see _second_owner's own docstring.

def test_two_owners_splits_a_pair_that_repeats_the_shared_surname():
    """'SMITH JOHN & SMITH MARY' -- the shared surname written out again on both sides."""
    pair = M._two_owners("SMITH JOHN & SMITH MARY")
    assert pair is not None
    a, b = pair
    assert (a.last, a.first) == ("SMITH", "JOHN")
    assert (b.last, b.first) == ("SMITH", "MARY")


def test_two_owners_splits_a_pair_that_omits_the_shared_surname():
    """Real board sample, 2026-12-03: 'CASSANDRA J' is Party B's first name + middle initial,
    sharing Party A's own surname ('Christie') -- not a person whose last name is 'Cassandra'."""
    pair = M._two_owners("CHRISTIE CHARLES C & CASSANDRA J")
    assert pair is not None
    a, b = pair
    assert (a.last, a.first, a.middle) == ("CHRISTIE", "CHARLES", "C")
    assert (b.last, b.first, b.middle) == ("CHRISTIE", "CASSANDRA", "J")


def test_two_owners_splits_a_pair_with_its_own_distinct_surname():
    """Real board sample, 2026-12-03: Party B has a genuinely different surname of her own."""
    pair = M._two_owners("SUMTER SHIRLEY A & CONNIE D GADSDEN")
    assert pair is not None
    a, b = pair
    assert (a.last, a.first, a.middle) == ("SUMTER", "SHIRLEY", "A")
    assert (b.last, b.first, b.middle) == ("GADSDEN", "CONNIE", "D")


def test_two_owners_strips_joint_tenancy_noise_before_reconciling():
    """Real board sample, 2026-12-03: 'JTWRS' (Joint Tenants With Right of Survivorship) is not
    part of Party B's name -- after stripping it, a bare 'MICHAEL' shares Party A's surname."""
    pair = M._two_owners("TAYLOR RYAN T & MICHAEL JTWRS")
    assert pair is not None
    a, b = pair
    assert (a.last, a.first) == ("TAYLOR", "RYAN")
    assert (b.last, b.first) == ("TAYLOR", "MICHAEL")


def test_two_owners_none_on_a_single_owner_row():
    assert M._two_owners("SMITH JOHN") is None


def test_two_owners_none_when_either_side_is_an_entity():
    assert M._two_owners("ACME HOLDINGS LLC & SMITH MARY") is None
    assert M._two_owners("SMITH JOHN & ACME HOLDINGS LLC") is None


def test_two_owners_none_when_a_side_is_missing_a_first_name():
    """Richland's search requires a first AND last name for BOTH parties (module docstring point
    3) -- a last-name-only Party A can never be searched here."""
    assert M._two_owners("SMITH & JONES MARY") is None


def test_two_owners_none_when_party_b_is_pure_noise():
    """'JTWRS' alone, with nothing else, leaves no name at all for Party B once stripped."""
    assert M._two_owners("SMITH JOHN & JTWRS") is None


def test_two_owners_none_on_an_initial_only_name_component():
    """A bare single letter is an initial, not a real searchable first/last name (module's
    _plausible_name_token) -- on either side."""
    assert M._two_owners("SMITH JOHN & J") is None
    assert M._two_owners("S JOHN & SMITH MARY") is None


def test_two_owners_none_on_more_than_two_parts():
    assert M._two_owners("SMITH JOHN & SMITH MARY & SMITH BOB") is None


def test_two_owners_none_on_blank_owner():
    assert M._two_owners("") is None


def test_two_owners_none_on_html_entity_corrupted_owner_string():
    """Real board sample, 2026-12-03: an un-unescaped '&amp;' makes split_owners' own ';'
    separator fire INSIDE the entity, silently turning a government agency's name into a fake
    two-owner shape ('SC DEPT ... &amp' / ' TOURISM') -- _HTML_ENTITY_RX refuses to split it at
    all rather than risk exactly that."""
    assert M._two_owners("SC DEPT OF PARKS RECREATION &amp; TOURISM") is None
    assert M._two_owners("John S O&#39;Brien Jr & SMITH MARY") is None


def test_two_owners_none_on_a_government_or_business_name():
    """Real board samples, 2026-12-03: plain-ampersand government/business names that are not two
    people at all (_NON_PERSON_WORDS) -- none of these trip name_normalize's entity markers."""
    assert M._two_owners("RICHLAND COUNTY PARKS & RECREATION") is None
    assert M._two_owners("SOUTHERN BELL TEL & TEL") is None
    assert M._two_owners("RIVERBANKS ZOO AND GARDEN") is None


def test_two_owners_none_on_a_roman_numeral_suffix_not_a_second_person():
    """Real board sample, 2026-12-03: an apartment complex's two phases, not two people."""
    assert M._two_owners("PALMETTO TERRACE I & II") is None


# --- match_block / no_match_block shape ----------------------------------------------------

def test_match_block_shape_and_values():
    a, b = M._two_owners("SMITH JOHN & SMITH MARY")
    block = M.match_block(a, b, 1, NOW)
    assert block["spouse_name"] == "Smith, Mary"
    assert block["license_date"] is None       # not exposed by this flow (module docstring point 5)
    assert block["license_no"] is None
    assert block["book"] is None and block["page"] is None
    assert block["county_issued"] == "Richland"
    assert block["match_confidence"] == "high"
    assert block["searched_name"] == "SMITH, JOHN & SMITH, MARY"
    assert block["source"] == "richland_marriage_license"
    assert block["checked_at"] == NOW
    assert block["licenses_found"] == 1


def test_no_match_block_shape():
    b = M.no_match_block(NOW)
    assert b == {"status": "no_match", "checked_at": NOW, "source": "richland_marriage_license"}


# --- marriage_lookup: the two-owners early-exit never touches the network -----------------------

def test_marriage_lookup_single_owner_is_notwoowners_and_never_calls_search():
    status, count, pair = asyncio.run(M.marriage_lookup("SMITH JOHN", client=None))
    assert status == "notwoowners" and count == 0 and pair is None


def test_marriage_lookup_entity_pair_is_notwoowners():
    status, count, pair = asyncio.run(M.marriage_lookup("ACME HOLDINGS LLC & SMITH MARY", client=None))
    assert status == "notwoowners"


def test_marriage_lookup_blank_owner_is_notwoowners():
    status, count, pair = asyncio.run(M.marriage_lookup("", client=None))
    assert status == "notwoowners"


# --- enrich_richland_marriage: the row-level driver, marriage_lookup faked -----------------------

def lead(state="SC", county="Richland", owner="SMITH JOHN & SMITH MARY", raw=None):
    return NS(state=state, county=county, owner_name=owner, raw=raw if raw is not None else {})


@pytest.fixture
def fake_lookup(monkeypatch):
    box = {"result": ("ok", 0, None), "calls": []}

    async def fake(owner, client):
        box["calls"].append(owner)
        status, count, _ = box["result"]
        pair = M._two_owners(owner) if status != "notwoowners" else None
        return status, count, pair

    monkeypatch.setattr(M, "marriage_lookup", fake)
    monkeypatch.delenv(M.ENV_FLAG, raising=False)
    return box


def run(leads):
    return asyncio.run(M.enrich_richland_marriage(leads))


def test_only_sc_richland_two_owner_rows_are_targeted(fake_lookup):
    L = [lead(), lead(state="SC", county="Anderson"), lead(state="NC", county="Richland"),
         lead(county="Richland County")]          # " County" suffix normalized the same way
    run(L)
    assert fake_lookup["calls"] == ["SMITH JOHN & SMITH MARY", "SMITH JOHN & SMITH MARY"]


def test_match_found_is_stamped_with_the_spouse(fake_lookup):
    fake_lookup["result"] = ("ok", 1, None)
    L = [lead()]
    st = run(L)
    assert L[0].raw["marriage_license"]["spouse_name"] == "Smith, Mary"
    assert L[0].raw["marriage_license"]["licenses_found"] == 1
    assert st["match"] == 1 and st["searched"] == 1


def test_mismatched_pair_is_a_dated_no_match_not_a_false_positive(fake_lookup):
    """The live negative test (module docstring point 4), exercised through the full driver: a
    real '0 licenses found' answer must stamp a no_match block, never a match."""
    fake_lookup["result"] = ("ok", 0, None)
    L = [lead(owner="SMITH JOHN & SMITH MARY")]
    st = run(L)
    block = L[0].raw["marriage_license"]
    assert block["status"] == "no_match"
    assert block["source"] == "richland_marriage_license"
    assert block["checked_at"]            # a real timestamp, not blank
    assert st["no_match"] == 1
    assert st["match"] == 0


def test_error_status_stamps_nothing(fake_lookup):
    fake_lookup["result"] = ("error", 0, None)
    L = [lead()]
    st = run(L)
    assert "marriage_license" not in L[0].raw
    assert st["unchecked_error"] == 1


def test_existing_block_is_not_searched_again(fake_lookup):
    L = [lead(raw={"marriage_license": {"status": "no_match", "checked_at": NOW}})]
    run(L)
    assert fake_lookup["calls"] == []


def test_single_owner_row_is_skipped_without_a_fake_and_without_touching_the_network():
    """No monkeypatch here on purpose -- the real marriage_lookup's two-owners early-exit never
    calls _search()/httpx, so this exercises the real driver end to end, offline."""
    L = [lead(owner="SMITH JOHN")]
    st = run(L)
    assert "marriage_license" not in L[0].raw
    assert st["skipped_not_two_owners"] == 1 and st["searched"] == 0


def test_disabled_flag_skips_everything(fake_lookup, monkeypatch):
    monkeypatch.setenv(M.ENV_FLAG, "0")
    L = [lead()]
    st = run(L)
    assert st.get("disabled") is True
    assert fake_lookup["calls"] == []


def test_max_per_run_caps_the_batch(fake_lookup, monkeypatch):
    monkeypatch.setattr(M, "MAX_PER_RUN", 2)
    L = [lead(owner=f"PERSON{i} ALICE & PERSON{i} BOB") for i in range(5)]
    st = run(L)
    assert st["targets"] == 2 and len(fake_lookup["calls"]) == 2
