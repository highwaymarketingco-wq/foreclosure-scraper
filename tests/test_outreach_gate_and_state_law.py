"""Texts and call openers off until the board is finished; state law values from one table."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

from foreclosure_scraper import outreach as O
from foreclosure_scraper import state_law
from foreclosure_scraper.enrichment_upset_bid import enrich_upset_bid
from foreclosure_scraper.models import Listing, ListingType

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))


def _li(**kw):
    base = dict(source="test", source_url="http://x", listing_type=ListingType.FORECLOSURE_SALE,
                state="NC", county="Wake", street_address="1 Test Rd", owner_name="SAMPLE PERSON",
                raw={"skip_trace": {"owner_mailing_address": "PO Box 1, Raleigh NC 27601",
                                    "phone_numbers": ["(919) 555-0100"]}})
    base.update(kw)
    return Listing(**base)


def _quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(O, "CRM_PATH", tmp_path / "crm.json")
    monkeypatch.setattr(O, "MAILLIST_PATH", tmp_path / "mail.csv")


def test_no_draft_is_generated_but_mailing_stays(tmp_path, monkeypatch):
    monkeypatch.delenv("OUTREACH_TEXTS_AND_OPENERS", raising=False)
    _quiet(tmp_path, monkeypatch)
    li = _li()
    O.generate_outreach([li])
    o = li.raw["outreach"]
    assert "sms" not in o and "sms" not in o["channels"]
    assert "letter" not in o and "email" not in o
    assert o["mailing_address"] and o["phones"]


def test_a_stored_text_is_not_carried_forward(tmp_path, monkeypatch):
    monkeypatch.delenv("OUTREACH_TEXTS_AND_OPENERS", raising=False)
    _quiet(tmp_path, monkeypatch)
    li = _li()
    li.raw["outreach"] = {"owner": "SAMPLE PERSON", "sms": "stored"}
    O.generate_outreach([li])
    assert "sms" not in li.raw["outreach"]


def test_call_opener_is_empty_while_off(monkeypatch):
    import call_list_daily as DL
    monkeypatch.delenv("OUTREACH_TEXTS_AND_OPENERS", raising=False)
    assert DL.say_this({"street_address": "1 Test Rd"}, {"lane": "A", "facts": {}}) == ""
    monkeypatch.setenv("OUTREACH_TEXTS_AND_OPENERS", "1")
    assert DL.say_this({"street_address": "1 Test Rd"}, {"lane": "A", "facts": {}})


def test_upset_period_is_the_cited_ten_days():
    assert state_law.NC_UPSET_PERIOD_DAYS == 10
    assert "45-21.27" in state_law.CITATIONS["NC_UPSET_PERIOD_DAYS"]
    now = datetime(2026, 12, 20)
    open_li = _li(sale_date=now - timedelta(days=10), raw={})
    shut_li = _li(sale_date=now - timedelta(days=11), raw={})
    enrich_upset_bid([open_li, shut_li], now=now)
    assert open_li.raw["upset_bid"]["in_window"] is True
    assert open_li.upset_bid_deadline == now
    assert "upset_bid" not in shut_li.raw


def test_dashboard_uses_the_same_period_and_labels_assessed_figures():
    js = (REPO / "docs" / "dashboard.js").read_text()
    assert f"const UPSET_BID_EST_DAYS = {state_law.NC_UPSET_PERIOD_DAYS};" in js
    assert "(assessed, unverified)" in js
