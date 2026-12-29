"""Lead view, private record fields and the state-law table. All names and places are made up."""
from datetime import date

import pytest

from foreclosure_scraper import lead_records, lead_view, state_law

TODAY = date(2026, 12, 29)
BARE = {"county": "Testco", "state": "NC", "owner_name": "SAMPLE OWNER", "raw": {}}


def test_defaults_are_unknown_and_nothing_is_guessed():
    rec = lead_records.default_record()
    values = {f["label"]: f["value"] for f in lead_view.quick_view(BARE, rec, TODAY)}
    for label in ("Value as it sits", "Tax years unpaid", "Owner status", "Occupancy", "Owners / heirs"):
        assert values[label].startswith("unknown"), label
    assert values["Grade"].startswith("none")
    assert len(lead_view.first_call_facts(BARE, rec, TODAY)) == 16
    assert "none on row" in lead_view.render(BARE, rec, TODAY)


def test_county_value_is_labelled_not_person_checked():
    row = {**BARE, "raw": {"calc": {"as_is_value": 90000, "as_is_source": "county market value"}}}
    line = lead_view.quick_view(row, lead_records.default_record(), TODAY)[0]
    assert "county market value" in line["value"] and "not checked by a person" in line["value"]


def test_grade_needs_reason_and_disposition_needs_revisit():
    rec = lead_records.default_record()
    with pytest.raises(ValueError):
        lead_records.set_grade(rec, "A", " ", "someone", TODAY)
    with pytest.raises(ValueError):
        lead_records.set_disposition(rec, "said_no", None)
    with pytest.raises(ValueError):
        lead_records.set_field(rec, "occupancy", "vacant")
    assert rec == lead_records.default_record()


def test_contact_cap_and_do_not_contact():
    rec = lead_records.default_record()
    for _ in range(lead_records.CONTACT_CAP):
        lead_records.log_contact(rec, "Pat", "call", "no answer", TODAY)
    with pytest.raises(ValueError):
        lead_records.log_contact(rec, "PAT ", "call", "no answer", TODAY)
    lead_records.mark_do_not_contact(rec, "Lee")
    with pytest.raises(ValueError):
        lead_records.log_contact(rec, "lee", "call", "x", TODAY)


def test_editing_saves_only_on_success(tmp_path):
    p = tmp_path / "r.json"
    with lead_records.editing("k", p) as rec:
        lead_records.set_grade(rec, "B", "made-up reason", "tester", TODAY)
    with pytest.raises(ValueError):
        with lead_records.editing("k", p) as rec:
            rec["grade"] = "A"
            raise ValueError("boom")
    assert lead_records.load(p)["k"]["grade"] == "B"


def test_state_law_every_row_cited_and_unconfirmed_is_empty():
    rows = state_law.load_state_law()
    assert {r["state"] for r in rows} == {"NC", "SC"}
    assert all(r["citation"] for r in rows)
    assert all(r["value"] for r in rows if r["confirmed"])
    assert all(r["value"] is None for r in rows if not r["confirmed"])
    assert any(r["state"] == "NC" and r["topic"] == "Upset bid" and r["value"].startswith("10 days") for r in rows)
