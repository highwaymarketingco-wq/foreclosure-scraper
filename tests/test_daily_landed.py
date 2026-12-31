"""Rows the daily refresh adds: marked for enrichment, and not added twice. All values invented."""
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import daily_api_refresh as dar  # noqa: E402
import stamp_daily_landed as st  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402

URL = "https://example.test/listing/1"


def li(street=None, source="national.distressed", url=URL, **kw):
    base = dict(source=source, source_url=url, listing_type=ListingType.DISTRESSED, state="NC",
                county="Testwood", zip_code="28000", street_address=street, raw={})
    base.update(kw)
    return Listing(**base)


def test_a_row_that_lost_its_placeholder_address_is_not_added_again():
    fresh = dar._index_fresh([li("99999 Sample Ln")])
    patches, new_rows, _, _ = dar._build_patches([li()], fresh, apply_status=False, today="2000-01-02")
    assert new_rows == [] and len(patches) == 1


def test_a_shared_index_link_cannot_join_a_row_that_has_a_street():
    fresh = dar._index_fresh([li("900 Different Ave")])
    _, new_rows, _, _ = dar._build_patches([li("1 Old Rd")], fresh, apply_status=False, today="2000-01-02")
    assert len(new_rows) == 1


def run(prior, fresh):
    return dar._build_patches(prior, dar._index_fresh(fresh), apply_status=False, today="2000-01-02")


def matched(patches):
    return [p for p in patches.values() if "last_seen" in p]


def test_one_list_link_cannot_put_a_record_on_rows_in_two_counties():
    a, b = li(county="Testwood", zip_code=None), li(county="Otherwood", zip_code=None)
    patches, new_rows, _, _ = run([a, b], [li("9 New St", county=None, zip_code=None)])
    assert matched(patches) == [] and len(new_rows) == 1
    # (both rows share one dedupe key, so the choice is read from the matcher itself)
    got = dar._link_matches([a, b], dar._index_fresh([li("9 New St", zip_code=None)]))
    assert list(got) == [id(a)]


def test_rows_with_different_parcel_numbers_get_nothing():
    a, b = li(parcel_id="1111"), li(parcel_id="2222")
    patches, new_rows, _, _ = run([a, b], [li("99999 Sample Ln")])
    assert matched(patches) == [] and len(new_rows) == 1


def test_rows_naming_another_case_city_or_owner_get_nothing():
    for field, old, new in (("case_number", "A-1", "C-3"), ("city", "Alpha", "Gamma"),
                            ("owner_name", "Ann", "Bob")):
        patches, new_rows, _, _ = run([li(**{field: old})], [li("9 New St", **{field: new})])
        assert matched(patches) == [] and len(new_rows) == 1, field


def test_a_direct_link_match_also_needs_the_same_place():
    patches, new_rows, _, _ = run([li(county="Testwood", zip_code=None)],
                                  [li(county="Otherwood", zip_code=None)])
    assert matched(patches) == [] and len(new_rows) == 1


def test_a_record_matched_by_address_is_not_also_given_by_link():
    here, bare = li("1 Sample Ln", url=URL + "-old"), li()
    patches, new_rows, _, _ = run([here, bare], [li("1 Sample Ln")])
    assert new_rows == [] and "last_seen" not in patches[bare.dedupe_key()]


def test_the_link_needs_a_zip_or_county_in_common():
    bare = li(county=None, zip_code=None)
    patches, new_rows, _, _ = run([bare], [li("9 New St")])
    assert matched(patches) == [] and len(new_rows) == 1


def test_a_different_link_is_still_new():
    fresh = dar._index_fresh([li("1 Sample Ln", url=URL + "-b")])
    _, new_rows, _, _ = dar._build_patches([li()], fresh, apply_status=False, today="2000-01-02")
    assert len(new_rows) == 1


def test_new_rows_are_marked_except_court_rows():
    a, b = li(), li(source=dar.SC_PI_SLUG)
    dar._mark_landed(a), dar._mark_landed(b)
    assert a.raw["landed_by"] == st.MARK and "landed_by" not in b.raw


def test_stamp_skips_copies_and_court_rows_and_retypes_history_wording(tmp_path):
    db = tmp_path / "board.db"
    con = sqlite3.connect(db)
    con.execute("create table listings(id integer primary key, dedupe_key text, source text, doc text)")

    def add(i, url, kind="distressed", words=(), text="", source="national.distressed"):
        doc = {"first_seen": "2026-12-30T00:00:00", "source_url": url, "listing_type": kind,
               "description": text, "raw": {"distressed": {"matched_keywords": list(words)}}}
        con.execute("insert into listings values(?,?,?,?)", (i, f"k{i}", source, json.dumps(doc)))
    add(1, "u1", "lis_pendens", ["estate sale"])
    add(2, "u1")
    add(3, "u3", "tax_sale", ["tax sale"], "Seller acquired property from a tax sale.")
    add(4, "u4", "tax_sale", ["tax sale"], "To be sold at the county tax sale in May.")
    add(5, "u5", source="national.sc_public_index")
    got = {e["id"]: e["new"] for e in st.plan(con, "2026-12-29", True, Counter())}
    assert got[1] == {"landed_by": st.MARK, "listing_type": "distressed"}
    assert got[3]["listing_type"] == "distressed"
    assert got[4] == {"landed_by": st.MARK}
    assert 2 not in got and 5 not in got


def test_a_property_page_link_finds_a_row_whose_street_the_pull_lacks():
    page = "https://www.realtor.com/realestateandhomes-detail/1-Sample_Testwood"
    fresh = dar._index_fresh([li(url=page)])
    patches, new_rows, _, _ = dar._build_patches([li("12 Sample Ln", url=page)], fresh,
                                                 apply_status=False, today="2000-01-02")
    assert new_rows == [] and len(patches) == 1


def test_a_property_page_link_does_not_join_two_house_numbers():
    page = "https://www.realtor.com/realestateandhomes-detail/1-Sample_Testwood"
    fresh = dar._index_fresh([li("14 Other Ln", url=page)])
    _, new_rows, _, _ = dar._build_patches([li("12 Sample Ln", url=page)], fresh,
                                           apply_status=False, today="2000-01-02")
    assert len(new_rows) == 1
