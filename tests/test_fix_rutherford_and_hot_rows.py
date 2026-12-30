"""The second HOT recheck's fixes (2026-12-29)."""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_rutherford_and_hot_rows as F  # noqa: E402
from foreclosure_scraper import rutherford_roll  # noqa: E402
from foreclosure_scraper.distress_score import unscored_category  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.tax_binding import amount_only_total, restore_verified_tax  # noqa: E402

PIN = "0000000123"


def _roll(tmp_path, bills, owner="SAMPLE, PAT HEIRS", building=0):
    path = tmp_path / "bills.jsonl"
    path.write_text("".join(json.dumps({"AbstractType": "REI", "ParcelNumber": "555001", "BillYear": y,
                                        "Bill": str(y), "Values": {"AmountDue": v}}) + "\n" for y, v in bills))
    return F.Roll([{"Parcel_Number": "555001", "PIN": PIN, "Property_Owner": owner,
                    "Total_Building_Value_Assessed": building}], path, "2026-11-25")


def _row(**kw):
    row = {"source": F.HEIR, "listing_type": "estate_lead", "state": "NC", "county": "Rutherford",
           "parcel_id": PIN, "owner_name": "SAMPLE, PAT", "judgment_amount": 90.0,
           "property_kind": "land",
           "raw": {"amount_owed": {"value": 90.0, "source": "judgment"},
                   "distress_stack": {"tier": "HOT", "stack": 2, "categories": ["FINANCIAL", "LIFE_EVENT"],
                                      "signals": ["estate_lead", "recorded_debt"]}}}
    row.update(kw)
    return row


def _change(row, roll, parts=F.PARTS):
    return F.change_for(row, set(parts), roll, {}, Counter())


def test_no_bill_clears_the_figure_and_the_debt_signal_not_the_tier(tmp_path):
    row = _row()
    _change(row, _roll(tmp_path, []))
    assert row["judgment_amount"] is None and "amount_owed" not in row["raw"]
    assert row["raw"]["distress_stack"]["signals"] == ["estate_lead"]
    assert row["raw"]["distress_stack"]["tier"] == "HOT"
    assert rutherford_roll.says_nothing_unpaid(row["raw"])


def test_understated_figure_takes_every_unpaid_year_and_survives_a_re_enrich(tmp_path):
    row = _row()
    _change(row, _roll(tmp_path, [(2023, 100.0), (2024, 110.0), (2025, 120.0)]))
    assert row["judgment_amount"] == 330.0
    assert row["raw"]["tax_owed"]["years_delinquent"] == 3
    li = Listing.model_validate(dict(row, source_url="https://example.test/roll"))
    enrich_tax_owed([li])
    assert li.raw["tax_owed"]["balance"] == 330.0 and li.judgment_amount == 330.0


def test_a_later_county_search_block_stands_over_the_marker(tmp_path):
    row = _row()
    _change(row, _roll(tmp_path, []))
    row["raw"]["rutherford_wildfire"] = {"parcel": "555001", "amount_owed": 5.0}
    assert not rutherford_roll.says_nothing_unpaid(row["raw"])


def test_names_take_the_county_owner_only_where_a_surname_is_shared(tmp_path):
    roll = _roll(tmp_path, [], owner="SAMPLE, LEE JR HEIRS")
    row = _row(owner_name="SAMPLE, LEE SR")
    _change(row, roll, ["names"])
    assert row["owner_name"] == "SAMPLE, LEE JR HEIRS"
    other = _row(owner_name="EXAMPLE, ROBIN")
    _change(other, roll, ["names"])
    assert other["owner_name"] == "EXAMPLE, ROBIN"


def test_building_value_zero_removes_an_estimated_house_but_not_a_mobile_home(tmp_path):
    roll = _roll(tmp_path, [])
    foot = {"estimated": True, "est_living_sqft": 1260.0}
    row = _row(property_kind="single_family", living_sqft=1260.0)
    row["raw"]["footprint"] = dict(foot)
    _change(row, roll, ["phantom"])
    assert row["property_kind"] == "land" and row["living_sqft"] is None
    mobile = _row(property_kind="mobile", living_sqft=1260.0)
    mobile["raw"]["footprint"] = dict(foot)
    _change(mobile, roll, ["phantom"])
    assert mobile["property_kind"] == "mobile"


def test_a_marked_twin_is_unscored():
    groups = {PIN: [(1, F.HEIR, [["SAMPLE", "PAT"]], None),
                    (2, F.ROLL_ROWS[0], [["SAMPLE", "PAT"]], None),
                    (3, F.ROLL_ROWS[0], [["EXAMPLE", "ROBIN"]], None)]}
    marks = F.twin_patches(groups)
    assert [m[0] for m in marks] == [2]
    li = Listing.model_validate({"source": F.ROLL_ROWS[0], "listing_type": "tax_lien", "state": "NC",
                                 "county": "Rutherford", "source_url": "https://example.test/r",
                                 "raw": {"duplicate_of": marks[0][1]}})
    assert unscored_category(li) == "duplicate_row"


def test_a_list_balance_applies_to_a_tax_owed_with_no_years():
    rec = {"signal": "tax_lien", "verdict": "confirmed", "verifier": "tax_lien_pickens",
           "checked_at": "2099-01-01T00:00:00Z", "expires_at": "2099-02-01T00:00:00Z",
           "evidence": {"pin": "1111-22-33-4444", "amount_due": 75.0, "accounts_on_list": 1}}
    li = Listing.model_validate({"source": "counties_sc.sample_roll", "listing_type": "tax_lien",
                                 "state": "SC", "county": "Pickens", "parcel_id": "1111-22-33-4444",
                                 "source_url": "https://example.test/p",
                                 "raw": {"tax_owed": {"balance": 100.0, "kind": "delinquent_tax"},
                                         "verification": [rec]}})
    stats = restore_verified_tax([li])
    assert stats["amount_only"] == 1 and li.raw["tax_owed"]["balance"] == 75.0
    assert amount_only_total(li, dict(rec, evidence=dict(rec["evidence"], accounts_on_list=2))) is None


def test_the_kept_heir_row_takes_contact_facts_only_for_the_same_person():
    heir = {"owner_name": "SAMPLE, PAT", "raw": {}}
    twin = {"owner_name": "SAMPLE, PAT HEIRS", "judgment_amount": 40.0,
            "raw": {"owner_phone": {"phone": "x"}, "tax_owed": {"balance": 40.0}}}
    assert F.carry_over(heir, twin) == {"owner_phone": {"phone": "x"}, "tax_owed": {"balance": 40.0},
                                        "judgment_amount": 40.0}
    assert "owner_phone" not in F.carry_over({"owner_name": "SAMPLE, ROBIN", "raw": {}}, twin)


def test_hold_files_are_read_as_lists_or_lines(tmp_path):
    (tmp_path / "a.txt").write_text("1\n2\n")
    (tmp_path / "b.json").write_text("[3]")
    assert F.hold_ids([tmp_path / "a.txt", tmp_path / "b.json"]) == {1, 2, 3}
