"""R35: heirs against held jail rosters; a hit needs name and county, and is never published."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import heir_custody as H  # noqa: E402
from foreclosure_scraper.publish_internal import INTERNAL_BLOCKS  # noqa: E402

TODAY = date(2026, 12, 29)
HELD = {("NC", "wake")}
BOOK = {("NC", "TESTERMAN", "CASEY"): [{"county": "wake", "listed_now": True}]}
ROW = {"state": "NC", "county": "Wake", "raw": {}}


def test_name_order_follows_the_source():
    assert H.name_key("TESTERMAN CASEY", "county_record") == ("TESTERMAN", "CASEY")
    assert H.name_key("Casey Testerman", "obituary_survivor") == ("TESTERMAN", "CASEY")
    assert H.name_key("Testerman, Casey", "obituary_survivor") == ("TESTERMAN", "CASEY")
    assert H.name_key("TESTERMAN HOLDINGS LLC", "county_record") is None


def test_hit_needs_the_county_too():
    heirs = [{"name": "Casey Testerman", "source_kind": "obituary_survivor"}]
    assert H.search(ROW, heirs, HELD, BOOK, TODAY)["status"] == "county_match"
    other = dict(ROW, county="Durham")
    assert H.search(other, heirs, HELD, BOOK, TODAY)["status"] == "no_roster_held"


def test_searched_and_none_found_is_recorded():
    heirs = [{"name": "Lee Other", "source_kind": "obituary_survivor"}]
    b = H.search(ROW, heirs, HELD, BOOK, TODAY)
    assert b["status"] == "none_found" and b["heirs_searched"] == 1 and "matches" not in b


def test_block_is_internal():
    assert "heir_custody" in INTERNAL_BLOCKS
