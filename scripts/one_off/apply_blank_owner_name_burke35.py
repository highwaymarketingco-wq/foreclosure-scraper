#!/usr/bin/env python3
"""Approved patch (parent, 2026-12-23): fill owner_name on the 35 qualifying Burke rows
(exact-parcel-id match, non-registry source) from blank_owner_name_qualifying_2026-12-23.json.
Writes raw.owner_name_source alongside the name so neither has_independent_identity() nor
owner_compare.py's independent_fields_for() can ever read this fill back as independent
evidence (both proven by test: tests/test_owner_mailing_independent_identity.py and
scripts/one_off/test_owner_compare_ignores_stamp.py).

Undo-before-patch discipline: writes data/undo/blank_owner_name_burke35_2026-12-23.json
and prints its entry count BEFORE calling patch_rows_by_id. Row id only (patch_rows_by_id,
never patch_existing_rows/dedupe_key). Run under scripts/with_board_lock.sh.
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

REPO = Path("/Users/cashhigh/foreclosure-scraper")
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

# Inlined from the scratchpad-computed blank_owner_name_qualifying_2026-12-23.json
# ("Burke" key) at the time this already ran, so the historical record is self-contained
# and does not depend on a scratchpad path that does not survive past this session.
QUALIFYING = json.loads("""
[
    {
        "id": 182095,
        "source": "law_firms.kania",
        "parcel_id": "1299",
        "street_address": "151 Southview St",
        "board_owner_name": null,
        "matched_owner": "WOODBY, RONALD D;WOODBY, ANNA W",
        "matched_mailing": "151 SOUTHVIEW ST MORGANTON NC 28655",
        "matched_situs": "151 Southview St",
        "matched_parcel_id": "1299",
        "matched_field": "Record_Number",
        "matched_field_value": "1299",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 182097,
        "source": "law_firms.kania",
        "parcel_id": "45387",
        "street_address": "1600 Falls Road NW",
        "board_owner_name": null,
        "matched_owner": "CLARK, ROSETTA A",
        "matched_mailing": "1600 FALLS RD VALDESE NC 28690",
        "matched_situs": "0 Falls Rd Nw",
        "matched_parcel_id": "45387",
        "matched_field": "Record_Number",
        "matched_field_value": "45387",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 182102,
        "source": "law_firms.kania",
        "parcel_id": "61803",
        "street_address": "1033 Cooks River Rd",
        "board_owner_name": null,
        "matched_owner": "GILLILAND, JOE D HEIRS",
        "matched_mailing": "4976 ROCKY RIDGE RD CONNELLY SPRINGS NC 28612",
        "matched_situs": "1033 Cooks River Rd",
        "matched_parcel_id": "61803",
        "matched_field": "Record_Number",
        "matched_field_value": "61803",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 182103,
        "source": "law_firms.kania",
        "parcel_id": "35587",
        "street_address": "5149 Deer Meadow Lane",
        "board_owner_name": null,
        "matched_owner": "AGAPE FARM",
        "matched_mailing": "5149 DEER MEADOW LN MORGANTON NC 28655",
        "matched_situs": "5149 Deer Meadow Ln",
        "matched_parcel_id": "35587",
        "matched_field": "Record_Number",
        "matched_field_value": "35587",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 182258,
        "source": "law_firms.shapiro_ingle_powerbi",
        "parcel_id": "12544",
        "street_address": "1008 Tarvia Ave Northeast",
        "board_owner_name": null,
        "matched_owner": "WILSON, WINFRED B;WILSON, MARJORIE D",
        "matched_mailing": "1008 TARVIA ST VALDESE NC 28690",
        "matched_situs": "1008 Tarvia Ave Ne",
        "matched_parcel_id": "12544",
        "matched_field": "Record_Number",
        "matched_field_value": "12544",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593551,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "18601",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "WOODS, ERIC SCOTT JR;WOODS, ALISON MARIE",
        "matched_mailing": "2072 EAKER DR CHERRYVILLE NC 28021",
        "matched_situs": "0 Holly Dr",
        "matched_parcel_id": "18601",
        "matched_field": "Record_Number",
        "matched_field_value": "18601",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593553,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "24539",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "HALL, NATHANIEL B",
        "matched_mailing": "1030 OLD HWY 105 NEBO NC 28671",
        "matched_situs": "1030 Old Nc 105",
        "matched_parcel_id": "24539",
        "matched_field": "Record_Number",
        "matched_field_value": "24539",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593554,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "16956",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "LAKE JAMES MARINA, LLC",
        "matched_mailing": "9066 NC HWY 126 NEBO NC 28761",
        "matched_situs": "9066 Nc 126",
        "matched_parcel_id": "16956",
        "matched_field": "Record_Number",
        "matched_field_value": "16956",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593555,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "18439",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "RUTHERFORD, JAMES HAROLD",
        "matched_mailing": "6330 BENFIELDS LANDING RD NEBO NC 28761",
        "matched_situs": "6330 Benfields Landing Rd",
        "matched_parcel_id": "18439",
        "matched_field": "Record_Number",
        "matched_field_value": "18439",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593556,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "30775",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "PLATT, R TERRY;BROWN, SUSAN E",
        "matched_mailing": "6435 SOUTH SHORE DR NEBO NC 28761",
        "matched_situs": "6435 South Shore Dr",
        "matched_parcel_id": "30775",
        "matched_field": "Record_Number",
        "matched_field_value": "30775",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593557,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "38022",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "MORGANTON HOUSING AUTHORITY",
        "matched_mailing": "PO BOX 1053 RUTHERFORD COLLEGE NC 28671",
        "matched_situs": "100 Carolina St",
        "matched_parcel_id": "38022",
        "matched_field": "Record_Number",
        "matched_field_value": "38022",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593558,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "45724",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "VRH, ERROL C",
        "matched_mailing": "4715 EAST SHORES DR MORGANTON NC 28655",
        "matched_situs": "4715 E Shores Dr",
        "matched_parcel_id": "45724",
        "matched_field": "Record_Number",
        "matched_field_value": "45724",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593559,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "27433",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "SAPP, ELLEN PRICE",
        "matched_mailing": "P O BOX 391 WEST POINT GA 31833",
        "matched_situs": "6967 Prestwood Ln",
        "matched_parcel_id": "27433",
        "matched_field": "Record_Number",
        "matched_field_value": "27433",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593560,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "28461",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "WILBANKS, JOHN F;WILBANKS, JANET L",
        "matched_mailing": "1351 GROSVENOR SQUARE DR JACKSONVILLE FL 32207",
        "matched_situs": "6977 Prestwood Ln",
        "matched_parcel_id": "28461",
        "matched_field": "Record_Number",
        "matched_field_value": "28461",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593561,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "9578",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "CHISHOLM, RICHARD E;CHISHOLM, LISA L",
        "matched_mailing": "108 PINOAK CT CHAPEL HILL NC 27514",
        "matched_situs": "6345 Rockview Dr",
        "matched_parcel_id": "9578",
        "matched_field": "Record_Number",
        "matched_field_value": "9578",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593562,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "24192",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "GARBIN, CAROL N;GARBIN, ALBENO P",
        "matched_mailing": "85 TIMBERLAND TRAIL ARNOLDSVILLE GA 30619",
        "matched_situs": "7080 Grandview Cir",
        "matched_parcel_id": "24192",
        "matched_field": "Record_Number",
        "matched_field_value": "24192",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593563,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "26355",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "SMITH, JEFFREY I;SCHAUBLE, KATHERINE",
        "matched_mailing": "3908 MEADOWRIDGE DR CHARLOTTE NC 28226",
        "matched_situs": "7109 Grandview Ext",
        "matched_parcel_id": "26355",
        "matched_field": "Record_Number",
        "matched_field_value": "26355",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593564,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "20974",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "OSBORNE, DANIEL",
        "matched_mailing": "6784 GINGERCAKE RD NEWLAND NC 28657",
        "matched_situs": "6784 Gingercake Rd",
        "matched_parcel_id": "20974",
        "matched_field": "Record_Number",
        "matched_field_value": "20974",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593565,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "41129",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "THE DOUGLAS W. HUNDLEY REVOCABLE TRUST AGREEMENT DATED APRIL 14, 2015;THE MARGARET R. HUNDLEY REVOCABLE TRUST AGREEMENT DATED APRIL 16, 2015",
        "matched_mailing": "7116 GINGERCAKE RD NEWLAND NC 28657",
        "matched_situs": "7116 Gingercake Rd",
        "matched_parcel_id": "41129",
        "matched_field": "Record_Number",
        "matched_field_value": "41129",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593566,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "39815",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "BLANTON, SEAN;BLANTON, YASEMIN",
        "matched_mailing": "1751 N TALMAN AVE CHICAGO IL 60647",
        "matched_situs": "7169 Joe Johnson St",
        "matched_parcel_id": "39815",
        "matched_field": "Record_Number",
        "matched_field_value": "39815",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593567,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "43747",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "CARRAWAY, BERT R JR",
        "matched_mailing": "8165 JOE POORE RD NEWLAND NC 28657",
        "matched_situs": "8165 Joe Poore Rd",
        "matched_parcel_id": "43747",
        "matched_field": "Record_Number",
        "matched_field_value": "43747",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593568,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "41389",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "GLENN, STEPHAN D;GLENN, DIANNEE C",
        "matched_mailing": "420 CHESTNUT LN WESTON FL 33326",
        "matched_situs": "7764 Parks Mountain Dr",
        "matched_parcel_id": "41389",
        "matched_field": "Record_Number",
        "matched_field_value": "41389",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593569,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "41390",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "GLENN, STEPHAN D;GLENN, DIANNEE C",
        "matched_mailing": "420 CHESTNUT LANE WESTON FL 33326",
        "matched_situs": "7772 Parks Mountain Dr",
        "matched_parcel_id": "41390",
        "matched_field": "Record_Number",
        "matched_field_value": "41390",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593570,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "41385",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "WITTMAN, BRIAN JAMES;WITTMAN, MARY ALICE",
        "matched_mailing": "10 PHEASANT RUN HILTON HEAD ISLAND SC 29926",
        "matched_situs": "7697 Turtle Rock Rd",
        "matched_parcel_id": "41385",
        "matched_field": "Record_Number",
        "matched_field_value": "41385",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593571,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "41386",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "SHUGA, WILLIAM E;SHUGA, ISABELLE C",
        "matched_mailing": "P O BOX 31 FORT MYERS FL 33902",
        "matched_situs": "6163 Hemlock Ln",
        "matched_parcel_id": "41386",
        "matched_field": "Record_Number",
        "matched_field_value": "41386",
        "absentee": true,
        "out_of_state": true
    },
    {
        "id": 593572,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "12631",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "NORTON, MARTHA",
        "matched_mailing": "407 ERVIN ROAD MORGANTON NC 28655",
        "matched_situs": "407 Ervin Rd",
        "matched_parcel_id": "12631",
        "matched_field": "Record_Number",
        "matched_field_value": "12631",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593573,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "1560",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "BEACH, JOHN W JR",
        "matched_mailing": "P O BOX 126 MORGANTON NC 28680",
        "matched_situs": "220 Morehead St",
        "matched_parcel_id": "1560",
        "matched_field": "Record_Number",
        "matched_field_value": "1560",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593574,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "38281",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "SMYRNA BAPTIST CHURCH",
        "matched_mailing": "3500 BROWN MTN BEACH ROAD MORGANTON NC 28655",
        "matched_situs": "3500 Brown Mountain Beach Rd",
        "matched_parcel_id": "38281",
        "matched_field": "Record_Number",
        "matched_field_value": "38281",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593575,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "23702",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "MILLER, DAVID A;MILLER, CHERYL R",
        "matched_mailing": "2980 OAK FOREST LN MORGANTON NC 28655",
        "matched_situs": "1506 Goodman Lake Rd",
        "matched_parcel_id": "23702",
        "matched_field": "Record_Number",
        "matched_field_value": "23702",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593576,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "66618",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "HUFFMAN, TERESA DIANE",
        "matched_mailing": "5967 RHONEY RD CONNELLY SPRINGS NC 28612",
        "matched_situs": "305 CATAWBA AVE",
        "matched_parcel_id": "2784043318",
        "matched_field": "altparno",
        "matched_field_value": "66618",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 593577,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "10940",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "BARBEE, HARRY W;BARBEE, JANICE L",
        "matched_mailing": "3307 BRANDON RD MORGANTON NC 28655",
        "matched_situs": "3307 Brandon Rd",
        "matched_parcel_id": "10940",
        "matched_field": "Record_Number",
        "matched_field_value": "10940",
        "absentee": false,
        "out_of_state": false
    },
    {
        "id": 593578,
        "source": "counties_generic.arcgis_distress.burke_storm_damage",
        "parcel_id": "23896",
        "street_address": "CABIN 5101 Powerhouse Rd",
        "board_owner_name": null,
        "matched_owner": "MORGAN, ELIZABETH W;MORGAN, JAMES E",
        "matched_mailing": "PO BOX 934 GLEN ALPINE NC 28628",
        "matched_situs": "5101 Powerhouse Rd",
        "matched_parcel_id": "23896",
        "matched_field": "Record_Number",
        "matched_field_value": "23896",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 898115,
        "source": "law_firms.kania",
        "parcel_id": "37709",
        "street_address": "4736 Bill Epley Ave",
        "board_owner_name": null,
        "matched_owner": "PATTON, LOYD R;PATTON, ELIZABETH J",
        "matched_mailing": "4385 BILL EPLEY AVENUE MORGANTON NC 28655",
        "matched_situs": "4736 Bill Epley Ave",
        "matched_parcel_id": "37709",
        "matched_field": "Record_Number",
        "matched_field_value": "37709",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 898116,
        "source": "law_firms.kania",
        "parcel_id": "39751",
        "street_address": null,
        "board_owner_name": null,
        "matched_owner": "PATTON, LOYD R;PATTON, ELIZABETH M",
        "matched_mailing": "4385 BILL EPLEY AVENUE MORGANTON NC 28655",
        "matched_situs": "0 Bill Epley Ave",
        "matched_parcel_id": "39751",
        "matched_field": "Record_Number",
        "matched_field_value": "39751",
        "absentee": true,
        "out_of_state": false
    },
    {
        "id": 937769,
        "source": "national.landwatch",
        "parcel_id": "51979",
        "street_address": "106 Pier Point Drive",
        "board_owner_name": null,
        "matched_owner": "PEREZ, PATRICIO E;PEREZ, VICTORIA A",
        "matched_mailing": "478 BONIFAY AVE ORLANDO FL 32825",
        "matched_situs": "106 Pier Point Dr",
        "matched_parcel_id": "51979",
        "matched_field": "Record_Number",
        "matched_field_value": "51979",
        "absentee": true,
        "out_of_state": true
    }
]
""")
assert len(QUALIFYING) == 35, f"expected 35 qualifying Burke rows, got {len(QUALIFYING)}"

TODAY = date.today().isoformat()
UNDO_PATH = REPO / "data" / "undo" / "blank_owner_name_burke35_2026-12-23.json"


def main() -> None:
    conn = board_db.connect()
    undo = {}
    patches = {}
    skipped_stale = []

    for row in QUALIFYING:
        lid = row["id"]
        cur = conn.execute("SELECT dedupe_key, doc FROM listings WHERE id=?", (lid,)).fetchone()
        if cur is None:
            skipped_stale.append((lid, "not_found"))
            continue
        dedupe_key, doc = cur
        rec = json.loads(doc)
        cur_owner_name = rec.get("owner_name")
        if cur_owner_name and str(cur_owner_name).strip():
            skipped_stale.append((lid, f"no longer blank: {cur_owner_name!r}"))
            continue
        undo[str(lid)] = {
            "dedupe_key": dedupe_key,
            "owner_name_before": cur_owner_name,
            "raw_owner_name_source_before": (rec.get("raw") or {}).get("owner_name_source"),
        }
        patches[lid] = {
            "_expect_key": dedupe_key,
            "owner_name": row["matched_owner"],
            "raw": {"owner_name_source": {
                "source": "parcel lookup",
                "matched_field": row["matched_field"],
                "date": TODAY,
            }},
        }

    if skipped_stale:
        print(f"SKIPPED (stale/no-longer-blank), not patched: {skipped_stale}")

    print(f"undo entries to write: {len(undo)}")
    UNDO_PATH.parent.mkdir(parents=True, exist_ok=True)
    UNDO_PATH.write_text(json.dumps(undo, indent=2))
    written_back = json.loads(UNDO_PATH.read_text())
    assert len(written_back) == len(undo), "undo file entry count mismatch after write"
    print(f"undo file written and confirmed: {UNDO_PATH} ({len(written_back)} entries)")

    print(f"patching {len(patches)} rows by id...")
    result = board_db.patch_rows_by_id(patches, {
        "notes": "blank_owner_name_burke35_2026-12-23: fill owner_name from exact-parcel-"
                 "matched GIS lookup, non-registry sources only, stamped raw.owner_name_source "
                 "so has_independent_identity/owner_compare can never read it back as "
                 "independent evidence"})
    print("result:", result)


if __name__ == "__main__":
    main()
