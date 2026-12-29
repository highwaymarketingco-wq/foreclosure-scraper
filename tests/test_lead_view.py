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


def _tax_row(verdict="confirmed", listed=3, **ev):
    evidence = {"tax_parcel_row_own": True, "years_delinquent": 4, "total_delinquent": 1234.5, **ev}
    check = {"signal": "tax_lien", "verdict": verdict, "checked_at": "2026-12-20", "verifier": "testco_tax",
             "verifier_version": "99", "source": "county site", "evidence": evidence}
    owed = {"years_delinquent": listed, "source": "made-up list", "balance": 500}
    return {**BARE, "parcel_id": "100-200", "raw": {"tax_owed": owed, "verification": [check]}}


def _tax_value(row):
    return lead_view.quick_view(row, lead_records.default_record(), TODAY)[1]["value"]


def test_tax_line_shows_verifier_figures_for_this_parcel():
    assert _tax_value(_tax_row()).startswith("4 ($1,234.50); check: confirmed")
    assert _tax_value(_tax_row(verdict="stale")).startswith("none:")
    assert "sold at a tax sale" in _tax_value(_tax_row(sold_at_tax_sale_on="2026-01-05"))


@pytest.mark.parametrize("row, status", [
    (_tax_row(verdict="unconfirmed", years_delinquent=0, total_delinquent=0), "could not decide"),
    (_tax_row(verdict="wall"), "cannot be checked by code"),
    (_tax_row(tax_parcel_row_own=False, pin="999-999"), "different parcel"),
    (_tax_row(verdict="stale", tax_parcel_row_own=False), "not tied to this row's parcel"),
    (_tax_row(verdict="unconfirmed", sold_at_tax_sale_on="2026-01-05", years_delinquent=None,
              tax_parcel_row_own=False), "not tied to this row's parcel"),
])
def test_tax_line_falls_back_to_the_list_figure(row, status):
    value = _tax_value(row)
    assert value.startswith("3 (from the list") and status in value
    assert "1,234" not in value
    del row["raw"]["tax_owed"]
    assert _tax_value(row).startswith("unknown:") and status in _tax_value(row)


def test_sold_without_years_never_reads_zero():
    row = _tax_row(verdict="unconfirmed", sold_at_tax_sale_on="2026-01-05", years_delinquent=None,
                   total_delinquent=None)
    assert _tax_value(row).startswith("3 (from the list")


def test_shared_and_url_keys_take_no_record():
    a = {"state": "NC", "county": "Testco", "parcel_id": "100-200", "street_address": "1 Invented Rd"}
    assert lead_records.shared_key_reason("parcel:NC:testco:100200", [a]) is None
    assert lead_records.shared_key_reason("parcel:NC:testco:100200", [a, {**a, "parcel_id": "100200"}]) is None
    assert lead_records.shared_key_reason("url:http://example.invalid/list", [a])
    assert lead_records.shared_key_reason("url:None", [])
    for other in ({"county": "Elsewhere"}, {"street_address": "2 Invented Rd"}, {"parcel_id": "300"}):
        assert lead_records.shared_key_reason("k", [a, {**a, **other}]), other
    bare = {"state": "NC", "county": "Testco"}
    assert lead_records.shared_key_reason("case:NC:testco:1", [bare, bare])


def test_do_not_contact_is_shown_and_follows_person_and_number(tmp_path):
    p = tmp_path / "r.json"
    lead_records.suppress(p, person="Quill Madeup", number="(555) 010-0199")
    with lead_records.editing("other", p) as rec:
        lead_records.mark_do_not_contact(rec, "Lee Invented")
    blocked = lead_records.suppressed(lead_records.load(p))
    row = {**BARE, "owner_name": "MADEUP QUILL", "raw": {"owner_phone": {"phone": "555-010-0199"}}}
    text = lead_view.render(row, lead_records.default_record(), TODAY, suppressed=blocked)
    assert text.startswith("*** DO NOT CONTACT: person quill madeup")
    assert "number ending 0199" in text and "010-0199" not in text
    assert "DO NOT CONTACT" not in lead_view.render(BARE, lead_records.default_record(), TODAY, suppressed=blocked)
    with pytest.raises(ValueError):
        lead_records.log_contact(lead_records.default_record(), "Invented Lee", "call", "x", TODAY,
                                 blocked=blocked["persons"])
    rec = lead_records.default_record()
    lead_records.mark_do_not_contact(rec, "Pat")
    assert "DO NOT CONTACT: person pat" in lead_view.render(BARE, rec, TODAY)


def test_cli_refuses_a_shared_key_but_keeps_do_not_contact(tmp_path, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "lead_view_cli", Path(__file__).resolve().parents[1] / "scripts" / "lead_view.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    rows = [{**BARE, "parcel_id": "1", "county": c} for c in ("Testco", "Elsewhere")]
    monkeypatch.setattr(cli, "select_rows", lambda db, **kw: (("shared", r) for r in rows))
    p = tmp_path / "r.json"
    base = ["--records", str(p)]
    assert cli.main(base + ["grade", "--key", "shared", "--grade", "B", "--reason", "x", "--grader", "t"]) == 2
    assert not p.exists()
    assert cli.main(base + ["contact", "--key", "shared", "--person", "Pat Sample", "--do-not-contact"]) == 0
    assert "shared" not in lead_records.load(p)
    assert "pat sample" in lead_records.suppressed(lead_records.load(p))["persons"]


def test_road_only_rows_are_not_one_property_and_initials_do_not_lift_do_not_contact():
    a = {"state": "NC", "county": "Testco", "street_address": "Invented Rd", "owner_name": "Quill Madeup"}
    assert lead_records.shared_key_reason("k", [a, {**a, "owner_name": "Pat Sample"}])
    assert lead_records.name_matches("Quill A Madeup", "MADEUP QUILL")
    assert lead_records.name_matches("Quill Madeup Jr", "MADEUP QUILL")
    assert lead_records.name_matches("Quill Avery Madeup", "MADEUP QUILL A")
    assert not lead_records.name_matches("Quill Avery Madeup", "MADEUP QUILL B")
    assert not lead_records.name_matches("Avery Madeup", "MADEUP QUILL A")
    numbered = {**a, "street_address": "12 Invented Rd"}
    assert lead_records.shared_key_reason("k", [numbered, numbered]) is None


def test_initials_only_first_name_beside_a_co_owner_stays_do_not_contact():
    assert lead_records.name_matches("J Madeup", "J MADEUP AND PAT SAMPLE")
    assert lead_records.name_matches("J T Madeup", "MADEUP J T & SAMPLE PAT")
    assert lead_records.name_matches("J Madeup Jr", "MADEUP J & SAMPLE PAT")
