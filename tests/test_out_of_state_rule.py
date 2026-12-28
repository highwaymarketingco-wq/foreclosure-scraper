"""A street suffix read as a state ('RD', 'DR', 'ST', 'LN', 'CT') is not out of state (2026-12-28).

All names and addresses here are invented."""
from __future__ import annotations

from datetime import date

import pytest

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.absentee_rule import line_state, other_state_code, out_of_state_owner
from foreclosure_scraper.enrichment_lead_signals import _signal_stack
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 28)
STREET = "12 SAMPLE CT"


def om(mailing, st, **kw):
    return {"mailing": mailing, "mail_state": st, "out_of_state": True, **kw}


@pytest.mark.parametrize("block", [
    om("40 OTHER RD", "RD"),
    om("40 OTHER DR", "DR"),
    om("40 OTHER ST", "ST"),
    om("40 OTHER LN", "LN"),
    om("40 OTHER CT", "CT"),                                  # court, no zip
    om("40 OTHER CT 29715", "CT"),                            # the zip is not a Connecticut zip
    om("40 OTHER PATH PA", "PA"),
    om("40 OTHER RD SAMPLEVILLE MD", "MD"),
    om(STREET, "CT"),                                         # the property street itself
    om(STREET, "GA"),
    om("12 SAMPLE COURT 28801", "CT"),
    om("40 OTHER RD SAMPLEVILLE NC 28801", "NC"),             # the property's own state
    om("40 OTHER RD SAMPLEVILLE 28801", None),                # flag with no code behind it
    om("40 OTHER RD SAMPLEVILLE ON K1A0B1", "ON"),            # not a US state or territory
])
def test_false_out_of_state_is_dropped(block):
    before = dict(block)
    assert out_of_state_owner(block, "NC", STREET) is False
    assert block == before                                    # raw data is not touched


@pytest.mark.parametrize("block", [
    om("40 OTHER RD SAMPLEVILLE GA 30301", "GA"),
    om("40 OTHER RD SAMPLEVILLE GA", "GA"),
    om("40 OTHER RD SAMPLEVILLE CT 06001", "CT"),
    om("40 OTHER RD SAMPLEVILLE CT 6001", "CT"),              # leading zero dropped by the roll
    om("40 OTHER RD SAMPLEVILLE CT 060011234", "CT"),
    om("40 OTHER RD SAMPLEVILLE CT", "CT", state="CT"),       # a separate state field says so
    om("40 OTHER RD SAMPLEVILLE CT", "CT", zip="06001"),
    om("40 OTHER RD SAMPLEVILLE 06001", "CT"),                # code from a column, not the line
    om("40 OTHER RD SAMPLEVILLE MD 20850", "MD"),
    om("PO BOX 9 SAMPLEVILLE PA 15001", "PA"),
    om("40 OTHER RD SAMPLEVILLE NJ 7001", None, state="NJ"),
    om("UNIT 9 BOX 9 APO AE 09001", "AE"),
])
def test_real_other_state_still_counts(block):
    assert out_of_state_owner(block, "NC", STREET) is True


def test_never_sets_a_flag():
    assert not out_of_state_owner({"mailing": "40 OTHER RD SAMPLEVILLE GA 30301", "mail_state": "GA"}, "NC")
    assert other_state_code("40 OTHER RD GA", "NC") is None


def test_producer_line_state():
    assert line_state("40 OTHER CT", "NC", STREET) is None
    assert line_state("40 OTHER RD", "NC") is None
    assert line_state("40 OTHER RD SAMPLEVILLE SC 29150", "SC") == "SC"
    assert line_state("40 OTHER RD SAMPLEVILLE CT 06001", "SC") == "CT"


def lead(block, **kw):
    return Listing(source="counties_nc.other", source_url="https://example.test/1", listing_type="estate_lead",
                   state="NC", county="Testcounty", city="Testtown", zip_code="28801", owner_name="TESTOWNER HEIRS",
                   street_address=STREET, parcel_id="2370-01-2222", raw={"owner_mailing": block}, **kw)


def scored(block):
    li = lead(block)
    D.score_board([li], today=TODAY)
    return li.raw["distress_stack"]


def test_scorer_and_signal_list_agree():
    false = om(STREET, "CT", absentee=False)
    real = om("40 OTHER RD SAMPLEVILLE GA 30301", "GA", absentee=True)
    a, b = scored(false), scored(real)
    assert a["out_of_state"] is False and b["out_of_state"] is True
    assert b["score"] - a["score"] == 12                      # +8 absentee, +4 out of state
    assert "out_of_state_owner" not in _signal_stack(lead(false), TODAY)["signals"]
    assert "out_of_state_owner" in _signal_stack(lead(real), TODAY)["signals"]


def test_absentee_alone_still_counts():
    ds = scored(om("40 OTHER RD", "RD", absentee=True))
    assert ds["absentee"] is True and ds["out_of_state"] is False
