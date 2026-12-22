"""scripts/zacchaeus_grid_corrector.py's plan_corrections() -- item 1 (DPA audit 2026-12-22).
Pure, read-only logic against a hand-built sqlite3 db (the real listings schema, no board_db
module calls at all -- board_db.connect()/append_new_rows() route through a repo-root marker
file to whatever this checkout's REAL board.db is, ignoring any path argument, so a test must
never call them directly). Every parcel/address here is fictional."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "src"))

import zacchaeus_grid_corrector as C  # noqa: E402
from foreclosure_scraper.scrapers.law_firms.zacchaeus import _row_to_listing  # noqa: E402

SCHEMA = """CREATE TABLE listings (
    id INTEGER PRIMARY KEY, dedupe_key TEXT, state TEXT, county TEXT, source TEXT,
    parcel_id TEXT, shared_refs TEXT, doc TEXT NOT NULL, updated_at REAL)"""


def _conn(rows: list[dict]) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute(SCHEMA)
    for d in rows:
        con.execute(
            "INSERT INTO listings (dedupe_key, state, county, source, parcel_id, doc, updated_at)"
            " VALUES (?,?,?,?,?,?,0)",
            (f"parcel:NC:{d['county'].lower()}:{d['parcel_id']}", "NC", d["county"],
             d["source"], d["parcel_id"], json.dumps(d)))
    con.commit()
    return con


def _board_row(**over) -> dict:
    base = {
        "source": "law_firms.zacchaeus", "source_url": "https://www.zls-nc.com/listings",
        "listing_type": "tax_sale", "property_kind": "unknown", "state": "NC",
        "county": "Guilford", "parcel_id": "92526",
        "sale_date": "2026-10-19T00:00:00", "upset_bid_deadline": "2026-11-20T00:00:00",
        "auction_status": "Upset Bidding in Progress", "owner_name": None, "defendant": None,
        "first_seen": "2026-09-15T00:00:00", "last_seen": "2026-12-16T00:00:00",
        "raw": {"zls": {"status": "Upset Bidding in Progress"}},
    }
    base.update(over)
    return base


GUILFORD_LIVE_GRID = {"office": "Guilford County", "parcel": "92526",
                       "status": "Upset Bidding in Progress", "sale": "10/7/2026",
                       "upset": "12/29/2026", "opening_bid": "$50,000",
                       "current_bid": "$55,125", "addr": "107 DUFFY AVE, GREENSBORO, NC 27403"}


def test_a_stale_existing_row_is_planned_as_an_update_not_a_new_row():
    con = _conn([_board_row()])
    fresh = [_row_to_listing(GUILFORD_LIVE_GRID, "law_firms.zacchaeus")]
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert len(plan["new_rows"]) == 0
    assert len(plan["updates"]) == 1
    u = plan["updates"][0]
    assert u["fields"]["upset_bid_deadline"].isoformat().startswith("2026-12-29")
    assert u["fields"]["opening_bid"] == 50000.0
    assert "zls" in u["raw"] and "upset_bid" in u["raw"]


def test_a_parcel_not_on_the_board_at_all_is_planned_as_a_new_row():
    con = _conn([_board_row()])  # only Guilford 92526 exists
    new_grid = {"office": "Rowan County", "parcel": "999999",
                "status": "Upset Bidding in Progress", "sale": "10/1/2026",
                "upset": "1/5/2027", "opening_bid": "$1,000", "current_bid": "$1,500",
                "addr": "1 NEW ST, SALISBURY, NC 28144"}
    fresh = [_row_to_listing(new_grid, "law_firms.zacchaeus")]
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert len(plan["updates"]) == 0
    assert [li.parcel_id for li in plan["new_rows"]] == ["999999"]


def test_a_parcel_matching_two_existing_rows_is_reported_as_a_duplicate_group():
    # the real Guilford 92526 pattern: one row per taxing unit (county + town) sharing a
    # parcel -- plan_corrections() must report the group, never silently pick one.
    con = _conn([
        _board_row(county="Scotland", parcel_id="010204", source="law_firms.zacchaeus"),
        _board_row(county="Scotland", parcel_id="010204", source="law_firms.zacchaeus",
                   raw={"zls": {"status": "City of Laurinburg"}}),
    ])
    dup_grid = {"office": "Scotland County", "parcel": "010204",
                "status": "Upset Bidding in Progress", "sale": "9/1/2026",
                "upset": "12/29/2026", "opening_bid": "$2,000", "current_bid": "$2,500",
                "addr": "2 DUP ST, LAURINBURG, NC 28352"}
    fresh = [_row_to_listing(dup_grid, "law_firms.zacchaeus")]
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert len(plan["duplicate_groups"]) == 1
    g = plan["duplicate_groups"][0]
    assert g["county"] == "Scotland" and g["parcel_id"] == "010204"
    assert len(g["board_ids"]) == 2
    # both rows in the group still get patched -- a duplicate decision is a human's to make,
    # not a reason to withhold the live data from either row.
    assert len(plan["updates"]) == 2


def test_an_unchanged_listing_field_is_not_planned_as_a_field_update():
    # sale_date on the board is the DEADLINE here (12/29), not the true courthouse-sale date
    # (10/7) -- _row_to_listing()'s own "actionable-date keying" surfaces whichever is later
    # as Listing.sale_date so the board's active-window filter doesn't strand the row; the
    # true sale date lives in raw.zls.sale_date instead. See zacchaeus.py's own comment.
    # raw.upset_bid.days_remaining is computed from "now", so raw itself is allowed to still
    # show up in the plan on a re-run (refreshing that counter is correct, desired behavior,
    # not something to suppress) -- only the four Listing-level _PATCH_FIELDS are asserted.
    con = _conn([_board_row(
        sale_date="2026-12-29T00:00:00", upset_bid_deadline="2026-12-29T00:00:00",
        opening_bid=50000.0, raw={"zls": {"status": "Upset Bidding in Progress"}})])
    fresh = [_row_to_listing(GUILFORD_LIVE_GRID, "law_firms.zacchaeus")]
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert len(plan["updates"]) == 1
    assert plan["updates"][0]["fields"] == {}


def test_hermes_file_key_names_are_normalized_to_what_row_to_listing_reads():
    # data/zacchaeus_grid_<date>.json (Hermes's capture format) uses tax_office/address/
    # sale_date/upset_deadline/notice_link, not the scraper's own office/addr/sale/upset/
    # notice_url shorthand -- confirmed against the real 2026-12-22 capture.
    hermes_row = {"tax_office": "Guilford County", "parcel": "92526",
                  "status": "Upset Bidding in Progress", "sale_date": "10/7/2026",
                  "upset_deadline": "12/29/2026", "opening_bid": "$50,000",
                  "current_bid": "$55,125", "address": "107 DUFFY AVE, GREENSBORO, NC 27403"}
    [li], pairs = C.fresh_listings([hermes_row])
    assert pairs == []
    assert li.county == "Guilford" and li.parcel_id == "92526"
    assert li.street_address and "DUFFY" in li.street_address
    assert li.opening_bid == 50000.0


def test_a_county_and_town_office_sharing_one_parcel_gets_the_county_backfilled_not_dropped():
    # the real pattern confirmed live in data/zacchaeus_grid_2026-12-22.json: "Scotland County
    # Tax Office" and "City of Laurinburg" share parcel 010013 29007, same sale, same amounts.
    county_row = {"tax_office": "Scotland County Tax Office", "parcel": "010013 29007",
                  "status": "Upset Bidding in Progress", "sale_date": "12/9/2026",
                  "upset_deadline": "12/21/2026", "opening_bid": "n/a",
                  "current_bid": "$3,377.65", "address": ""}
    muni_row = dict(county_row, tax_office="City of Laurinburg")
    fresh, pairs = C.fresh_listings([county_row, muni_row])
    assert [li.county for li in fresh] == ["Scotland", "Scotland"]
    assert len(pairs) == 1
    assert pairs[0]["parcel_id"] == "010013 29007" and pairs[0]["resolved_county"] == "Scotland"
    assert pairs[0]["county_office"] == "Scotland County Tax Office"
    assert pairs[0]["muni_office"] == "City of Laurinburg"
    # both rows now key-match the SAME existing board row, not a new county-less duplicate
    con = _conn([_board_row(county="Scotland", parcel_id="010013 29007")])
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["new_rows"] == []
    assert plan["duplicate_groups"] == []  # one existing row, not several -- no group to report
    assert {u["id"] for u in plan["updates"]} == {1}  # both fresh readings patch the same row


def test_a_muni_only_reading_with_no_county_sibling_anywhere_is_unresolved_not_added():
    # Maxton (deliberately excluded from _MUNICIPALITY_COUNTY -- it spans Robeson and
    # Scotland) with no county-office sibling in this fetch either: must never become a
    # county-less board row, and never guess a county.
    muni_only_grid = {"tax_office": "Town of Maxton", "parcel": "99999",
                       "status": "Upset Bidding in Progress", "sale_date": "12/9/2026",
                       "upset_deadline": "12/21/2026", "opening_bid": "n/a",
                       "current_bid": "$1,000", "address": ""}
    fresh, pairs = C.fresh_listings([muni_only_grid])
    assert pairs == [] and fresh[0].county is None
    con = _conn([_board_row(county="Guilford", parcel_id="92526")])  # unrelated existing row
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["new_rows"] == [] and plan["updates"] == []
    assert plan["unresolved"] == [{"parcel_id": "99999", "existing_matches": 0}]


def test_a_county_less_reading_still_matches_if_exactly_one_board_row_already_has_the_parcel():
    # Maxton again (span-county town, no map entry, no sibling this fetch) -- but the parcel
    # is ALREADY on the board under a real county from an earlier run, so the parcel-only
    # fallback match must still patch it, using the board's own county, never guessing.
    muni_only_grid = {"tax_office": "Town of Maxton", "parcel": "11040102201",
                       "status": "Upset Bidding in Progress", "sale_date": "12/9/2026",
                       "upset_deadline": "12/21/2026", "opening_bid": "n/a",
                       "current_bid": "$9,999", "address": ""}
    fresh, _pairs = C.fresh_listings([muni_only_grid])
    assert fresh[0].county is None
    con = _conn([_board_row(county="Robeson", parcel_id="11040102201")])
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["unresolved"] == [] and plan["new_rows"] == []
    assert len(plan["updates"]) == 1 and plan["updates"][0]["id"] == 1


def test_a_muni_only_reading_is_resolved_by_the_static_map_with_no_sibling_needed():
    # Town of Williamston, confirmed live in data/zacchaeus_grid_2026-12-22.json (parcel
    # 0502828), has NO county-office sibling in that fetch at all -- the static map alone
    # must resolve it to Martin County.
    row = {"tax_office": "Town of Williamston", "parcel": "0502828",
           "status": "Upset Bidding in Progress", "sale_date": "12/9/2026",
           "upset_deadline": "12/29/2026", "opening_bid": "n/a",
           "current_bid": "$1,000", "address": "401 S M.L.K. Jr Dr"}
    fresh, pairs = C.fresh_listings([row])
    assert fresh[0].county == "Martin"
    assert pairs == [{"parcel_id": "0502828", "resolved_county": "Martin",
                      "county_office": None, "muni_office": "Town of Williamston"}]


def test_a_town_that_spans_two_counties_is_left_unresolved_not_guessed():
    # Maxton lies mostly in Robeson County but partly in Scotland -- deliberately excluded
    # from the static map, confirmed live (data/zacchaeus_grid_2026-12-22.json parcel
    # 11040102201 had no county-office sibling and must stay unresolved, never guessed).
    row = {"tax_office": "Town of Maxton", "parcel": "11040102201",
           "status": "Upset Bidding in Progress", "sale_date": "12/9/2026",
           "upset_deadline": "n/a", "opening_bid": "n/a", "current_bid": "$500",
           "address": ""}
    fresh, pairs = C.fresh_listings([row])
    assert fresh[0].county is None and pairs == []
    con = _conn([_board_row(county="Robeson", parcel_id="999")])  # unrelated existing row
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["unresolved"] == [{"parcel_id": "11040102201", "existing_matches": 0}]


def test_a_parcel_never_on_the_board_that_is_already_dead_is_skipped_not_added():
    # 2026-12-22: zacchaeus.py's own dropped-dead-rows fix means _row_to_listing() no
    # longer returns None for a dead status, so a parcel this corrector has NEVER seen
    # before, already redeemed/completed, now parses to a real Listing -- it must be
    # reported, never added as a brand-new "lead" that was already dead on arrival.
    dead_grid = {"office": "Guilford County", "parcel": "99999",
                 "status": "Redeemed", "sale": "10/7/2026", "upset": "n/a",
                 "opening_bid": "$1,000", "current_bid": "$1,000", "addr": ""}
    fresh = [_row_to_listing(dead_grid, "law_firms.zacchaeus")]
    con = _conn([_board_row(parcel_id="92526")])  # unrelated existing row
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["new_rows"] == []
    assert plan["skipped_dead_on_arrival"] == [
        {"county": "Guilford", "parcel_id": "99999", "auction_status": "redeemed"}]


def test_a_parcel_never_on_the_board_with_a_live_status_is_still_added():
    con = _conn([_board_row(parcel_id="92526")])  # unrelated existing row
    fresh = [_row_to_listing(GUILFORD_LIVE_GRID | {"parcel": "88888"}, "law_firms.zacchaeus")]
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["skipped_dead_on_arrival"] == []
    assert len(plan["new_rows"]) == 1 and plan["new_rows"][0].parcel_id == "88888"


def test_a_never_before_seen_parcel_with_a_county_and_muni_reading_becomes_one_new_row():
    # the real VM3 2026-12-22 pattern (Robeson/Lumberton, Richmond/Ellerbe): a parcel NEVER
    # before on the board appears twice in one fetch, once under the county tax office and
    # once under the town's -- fresh_listings()'s own pair-backfill gives both the SAME
    # county, so plan_corrections() used to append() them as two separate new_rows (append_
    # new_rows only dedupes against the board, never against its own batch). One board row,
    # carrying both taxing units, not a duplicate pair.
    county_row = {"office": "Robeson County Tax Office", "parcel": "322004018",
                  "status": "Pending Confirmation", "sale": "8/27/2026", "upset": "n/a",
                  "opening_bid": "n/a", "current_bid": "$3,860.60", "addr": ""}
    muni_row = {"office": "City of Lumberton", "parcel": "322004018",
                "status": "Pending Confirmation", "sale": "8/27/2026", "upset": "n/a",
                "opening_bid": "n/a", "current_bid": "$3,860.60", "addr": ""}
    fresh, pairs = C.fresh_listings([county_row, muni_row])
    assert len(pairs) == 1  # the pair-backfill fired, confirming both share a county
    con = _conn([_board_row(parcel_id="92526")])  # unrelated existing row
    plan = C.plan_corrections(fresh, con)
    con.close()
    assert plan["duplicate_groups"] == []
    assert len(plan["new_rows"]) == 1
    merged = plan["new_rows"][0]
    assert merged.parcel_id == "322004018"
    assert set(merged.raw["zls"]["tax_offices"]) == {
        "Robeson County Tax Office", "City of Lumberton"}
