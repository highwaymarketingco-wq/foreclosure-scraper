"""The three-valued absentee rule (absentee_rule.absentee_decision), 2026-12-23.

Cases are rows read by hand on the Mac board that day (seeds 1223 and 1224): 20 stored absentee
although the owner mails to the property, 20 stored not absentee although an address differed.
"""
import pytest

from foreclosure_scraper.absentee_rule import absentee_decision as d, is_po_box

SAME_HOUSE = [  # (situs, mailing, property city, property zip)
    ("104 RIVERWALK CIRCLE", "104 RIVERWALK CIR WEST COLUMBIA SC 29169", "West Columbia", "29169"),
    ("1407 DOGWOOD ROAD", "1407 DOGWOOD RD WEST COLUMBIA SC 29172", "West Columbia", "29172"),
    ("4169 GREENVIEW CT", "4169 GREENVIEW COURT TEGA CAY SC 29708", None, None),
    ("6090 LAURENT AV", "6090 LAURENT AVE FORT MILL SC 29715", None, None),
    ("4508 N JORDAN", "4508 JORDAN RD GREER SC 29651", None, None),
    ("394 ALEXANDER LOVE HWY W", "394 W ALEXANDER LOVE HWY YORK NC 29745", None, None),
    ("1652 DILWORTH RD W", "1652 DILWORTH RD W 28203 CHARLOTTE NC 28203", "Charlotte", "28203"),
    ("386 PRIMROSE WALK", "386 PRIMROSE WALK FORT MILL SC 29715", None, None),
    ("4226 NC 43 South", "4226 NC 43 South Macclesfield NC 27852", "Macclesfield", "27852"),
    ("4 E ST", "4 E ST GREENVILLE SC 29611", None, None),
    ("154 OSCAR LN A", "154 A OSCAR LN PICKENS SC 29671", None, None),
    ("1041 WEST CIR, GASTONIA, NC 28054", "1041 WEST CIRCLE", "Gastonia", None),
    ("61 HARWOOD RD", "61 HARWOOD RD BARNARDSVILLE NC 28709", None, None),
    ("165 MILFORD CT", "165 MILFORD DR GREER SC 29651", None, None),                    # suffix conflict: same house
    ("283 WILLOW BREEZE LN", "283 WILLOW BREEZE DR, LYMAN SC, 29365", "Lyman", "29365"),
    ("3357 DOWLING RD", "3357 DOWLING ST CHARLESTON SC 29405-7534", "NORTH CHARLESTON", None),
    ("601 CLEVELAND ST", "601 CLEVELAND ST 2E GREENVILLE SC 29601", None, None),        # unit after the street
    ("840 PECAN TREE LN", "840 PECAN TREE LN FORT MILL SC 298715", None, None),         # malformed zip
    ("5068 FIELDS RD", "5068 FIELDS RD MEGGETT SC 29449-6127", "HOLLYWOOD", None),      # one place name differs
    ("2865 RANGER DR", "2865 RANGER DR N CHARLESTON SC 29405", "NORTH CHARLESTON", None),
    ("4345 PERNA LN", "4345 PERNA LN PO BOX 211 IRON STATION NC 28080-0211", None, None),  # street line plus a box
    ("1065 LOCKMAN LN", "C/O ELIZABETH GARRISON 1065 LOCKMAN LANE LINCOLNTON NC 28092", None, None),
    ("20891 S NC HWY 109", "20891 S NC HWY 109 DENTON NC 27239", None, None),
    ("617 37TH AVE N", "617 37TH AVE N MYRTLE BEACH SC 29577", None, None),
    ("208 W POPLAR BRANCH DR MONCKS CORNER, SC 29461", "208W POPLAR BRANCH DR MONCKS CORNER, SC 29461", "MONCKS CORNER", "29461"),
    ("SPRINGSIDE        300 SPRINGSIDE CIR", "300 SPRINGSIDE CIR ANDERSON SC 29625", None, None),
]
ELSEWHERE = [
    ("300 Barrister Ln.", "14701 Philips Highway Ste. 300 Jacksonville FL 32256", "Richlands", "28574"),
    ("374 SEAN RIVER RD", "412 CALLIE DR MYRTLE BEACH SC 29588", None, None),
    ("658 BLUE RIDGE ST SPARTANBURG", "580 E MAIN ST SPARTANBURG SC 29302", "Spartanburg", None),
    ("1203 SESSION ST", "1201 SESSIONS ST MYRTLE BEACH SC 29577", None, None),
    ("7617 JEFFERSON DAVIS HWY", "7617 OLD JEFFERSON DAVIS HWY CAMERON NC", None, None),
    ("20 RIDGE ST", "20 RIDGE TOP ACRES RD ASHEVILLE NC 28806", None, None),
    ("152 BLUE TICK LN", "152 BLUE TICK LANE GASTONIA NC 28052", "Dallas", "28034"),   # other city AND zip
    ("123 MAIN ST", "PO BOX 9 RALEIGH NC 27601", "Shelby", "28150"),                    # box in another city and zip
    ("443 MAPLEWOOD RD MONCKS CORNER, SC 29461", "113LOU ROSE LN MONCKS CORNER, SC 29461", "MONCKS CORNER", "29461"),
    ("12 CASCADE RAPIDS CT", "BEDROCK LAND FINANCE LLC 3200 CHERRY CREEK SOUTH DR DENVER CO 80209", None, None),
]
UNKNOWN = [
    ("0 Three Hills DR", "4850 Three Hills Dr Winston Salem NC 27105", None, None),    # rule A
    ("OLD UNION MILLS RD", "150 OLD UNION MILLS RD UNION MILLS NC 28167", None, None),
    ("123 MAIN ST", "PO BOX 42 SHELBY NC 28150", "Shelby", "28150"),                    # PO box
    ("123 MAIN ST", "P.O. Box 42, Shelby NC", None, None),
    ("SC", "PO BOX 323 BONNEAU, SC 29431", None, None),                                 # no property address at all
    ("100 OAK", "100 OAK HILL RD CHARLOTTE NC 28202", None, None),
    ("123 MAIN ST", None, None, None),
    (None, "456 Oak Ave, Charlotte NC 28202", None, None),
]


@pytest.mark.parametrize("situs,mailing,city,zip_code", SAME_HOUSE)
def test_not_absentee_when_the_owner_mails_to_the_property(situs, mailing, city, zip_code):
    assert d(situs, mailing, city, zip_code) is False


@pytest.mark.parametrize("situs,mailing,city,zip_code", ELSEWHERE)
def test_absentee_when_number_street_or_city_and_zip_differ(situs, mailing, city, zip_code):
    assert d(situs, mailing, city, zip_code) is True


@pytest.mark.parametrize("situs,mailing,city,zip_code", UNKNOWN)
def test_unknown_is_none_never_true(situs, mailing, city, zip_code):
    assert d(situs, mailing, city, zip_code) is None


def test_po_box_is_recognised():
    assert is_po_box("PO BOX 42 SHELBY NC") and is_po_box("P O Box 9") and not is_po_box("42 BOXWOOD LN")


def test_the_scorer_gives_unknown_no_bonus():
    # distress_score reads bool(om.get("absentee")): None and False both earn nothing.
    assert not bool(d("123 MAIN ST", "PO BOX 42 SHELBY NC"))


def test_a_po_box_in_another_state_is_absentee():
    assert d("3811 ELMO RD", "PO BOX 401624 LAS VEGAS NV 89140-1624", None, None, "NC") is True
    assert d("3811 ELMO RD", "PO BOX 12 NEWTON NC 28658", None, None, "NC") is None


def test_the_shared_suffix_table_knows_the_short_forms():
    # 2026-12-23: sharing situs_match's table dropped TR / HY / PKY / CROSSING and made 985 rows
    # read as another street. They live in the one shared table now.
    assert d("3190 HORSE SHOE TR", "3190 HORSE SHOE TRAIL FORT MILL SC 29708") is False
    assert d("406 HERITAGE PKY", "406 HERITAGE PARKWAY FORT MILL SC") is False
    assert d("219 PEBBLE CREEK XING", "219 PEBBLE CREEK CROSSING FORT MILL SC 29715") is False


@pytest.mark.parametrize("mailing", ["TRYON 28782", "Charlotte NC 28277", "C/O PROPERTY MATTERS REALTY", "ATTN: JEFF BENFIELD",
                                     "Exempt Account", "NVA", "TBD Diggs Rd Morven NC 28119", "UNKNOWN ADDRESS", "0", "X X X X",
                                     "HIGHWAY BUILDING RALEIGH", "", None])
def test_a_mailing_with_no_street_number_and_no_box_is_not_usable_and_is_unknown(mailing):
    from foreclosure_scraper.absentee_rule import mailing_usable
    assert mailing_usable(mailing) is False
    assert d("123 MAIN ST", mailing, "Shelby", "28150", "NC") is None      # was absentee: the zip read as a number


def test_usable_mailings_and_the_street_field():
    from foreclosure_scraper.absentee_rule import mailing_usable, usable_mailing_line
    for m in ("12099 164TH COURT NE", "542BEULAH TABERNACLE DR", "PO BOX 9 RALEIGH NC 27601", "P O Box 12"):
        assert mailing_usable(m)
    assert usable_mailing_line({"mailing": "C/O ACME REALTY", "street": "12 OAK ST", "city": "SHELBY"}) == "12 OAK ST SHELBY"
    assert usable_mailing_line({"mailing": "C/O ACME REALTY", "situs": "12 OAK ST"}) is None   # situs never rescues


def test_a_mailing_that_omits_the_suffix_is_not_another_street():
    # 2026-12-23: '5 Misty Pond Durham NC' was read as 'street name differs' and stamped absentee.
    assert d("5 Misty Pond Ct", "5 Misty Pond Durham NC 27713", "Durham", "27713") is False
    assert d("3629 Stratford Rd", "3629 Stratford Durham NC 27707", "Durham", None) is False
    assert d("5 Misty Pond Ct", "5 Misty Pond Durham NC 27713") is None
    assert d("412 Millbrook Rd", "412 Millhouse Rd Castle Hayne NC 28429", "Castle Hayne", "28429") is True
    assert d("12 OAK ST", "12 OAK HILL RD SHELBY NC 28150", "Shelby", "28150") is True
