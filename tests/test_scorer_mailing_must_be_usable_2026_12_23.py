"""The scorer's contactable and out-of-state inputs use absentee_rule's one definition of a
usable mailing line (a street number or a box). 16,267 rows carried a line such as a city and
zip alone and were counted contactable (2026-12-23)."""
from datetime import date
from pathlib import Path

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing


def stack(mailing, **om):
    li = Listing(source="counties_nc.polk_delinquent_tax", source_url="https://example.test/p",
                 listing_type="tax_lien", state="NC", county="Polk", parcel_id="P1", owner_name="DOE JANE",
                 address="12 Oak St", raw={"owner_mailing": {"mailing": mailing, **om}})
    D.score_board([li], previous_path=Path("/nonexistent/previous.json"), today=date(2026, 12, 23))
    return li.raw["distress_stack"]


def test_a_city_and_zip_alone_is_not_contactable_and_not_out_of_state():
    ds = stack("TRYON 28782", out_of_state=True, mail_state="SC")
    assert not ds.get("contactable") and not ds.get("out_of_state")
    for line in ("C/O PROPERTY MATTERS REALTY", "Exempt Account", "UNKNOWN ADDRESS"):
        assert not stack(line).get("contactable"), line


def test_a_real_address_or_a_box_still_counts():
    ds = stack("410 Main St Greer SC 29650", out_of_state=True, mail_state="SC")
    assert ds.get("contactable") and ds.get("out_of_state")
    assert stack("PO BOX 12 TRYON NC 28782").get("contactable")
    # a usable street held in the block's separate fields rescues an unusable mailing line
    assert stack("TRYON 28782", street="9 Elm Rd", city="TRYON", mail_state="NC").get("contactable")


def test_without_the_rule_any_text_counted(monkeypatch):
    monkeypatch.setattr(D, "RULE_MAILING_MUST_BE_USABLE", False)
    assert stack("TRYON 28782").get("contactable")
