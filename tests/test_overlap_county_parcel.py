"""The "already on the board" check (2026-12-22): the parcel signature is scoped to the county,
two different house numbers are two properties, and a real match is reported, not just dropped.
Replayed against the board before this fix, 731 of 731 Columbus NC parcels, 285 of 1,969 Burke
and 248 of 1,610 Cleveland "matched" another county's row and were discarded."""
import shutil
import sys
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, dedupe, web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_scoped_scrapers as rss  # noqa: E402


def L(source, county, parcel=None, street=None, zip_code=None, **kw):
    base = dict(source=source, source_url=f"https://example.test/{source}/{county}/{parcel}/{street}",
                listing_type=ListingType.TAX_LIEN, state="NC", county=county, parcel_id=parcel,
                street_address=street, zip_code=zip_code, raw={})
    base.update(kw)
    return Listing(**base)


BOARD = [L("counties_nc.nc_ptscloud_delinquent_tax", "Beaufort", "6726", owner_name="KEYES, FANCY"),
         L("counties_nc.columbus_gis", "Columbus", "93422", "51 Ashworth Dr"),
         L("counties_nc.burke_wildfire_tax", "Burke", "39601", "211 Carbon City Rd"),
         L("counties_nc.buncombe_tax", "Buncombe", "967877412600000"),
         L("counties_generic.liensnc", None, None, "19 Gosnell Ave", "29349", state="SC")]


@pytest.fixture(params=["files", "database"])
def docs(request, tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear(); wa._LOAD_STAMPS.clear()
    d = tmp_path / "docs"; d.mkdir()
    wa.write_artifact([b.model_copy(deep=True) for b in BOARD], {"notes": "seed"}, docs_dir=d)
    if request.param == "database":
        monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
        board_db.import_from_docs(d, tmp_path / "board.db")
    yield d
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear()


def _append(docs, cands):
    return wa.append_new_rows(cands, {"notes": "t"}, docs_dir=docs)


def test_same_parcel_number_in_another_county_lands(docs):
    s = _append(docs, [L("counties_nc.nc_columbus_tax", "Columbus", "6726", owner_name="SIBBETT CHERYL")])
    assert s["added"] == 1 and s["already_on_board"] == 0 and s["cross_county_matches"] == 0


def test_same_county_and_parcel_but_another_house_number_lands(docs):
    s = _append(docs, [L("counties_nc.nc_columbus_tax", "Columbus", "93422", "87 Ashworth Dr")])
    assert s["added"] == 1 and s["released_by_house_number"] == 1


def test_same_county_parcel_and_house_number_is_skipped_and_reported(docs):
    s = _append(docs, [L("counties_nc.nc_columbus_tax", "Columbus", "93422", "51 Ashworth Drive")])
    assert s["added"] == 0 and s["already_on_board"] == 1
    assert s["attach_needed_total"] == 1
    a = s["attach_needed"][0]
    assert (a["source"], a["matched_source"], a["matched_county"]) == (
        "counties_nc.nc_columbus_tax", "counties_nc.columbus_gis", "Columbus")
    assert s["skipped_by_matched_county"] == {"counties_nc.nc_columbus_tax | Columbus -> Columbus": 1}


def test_a_rescrape_by_the_same_source_is_skipped_without_an_attach(docs):
    s = _append(docs, [L("counties_nc.burke_wildfire_tax", "Burke", "39601", "211 Carbon City Rd")])
    assert s["added"] == 0 and s["attach_needed_total"] == 0


def test_zero_padded_parcel_still_meets_its_bare_form(docs):
    s = _append(docs, [L("counties_nc.asheville_helene", "Buncombe", "9678774126")])
    assert s["added"] == 0 and s["already_on_board"] == 1
    padded = dedupe._strong_sigs(L("s", "Buncombe", "967877412600000"))
    assert ("p", "9678774126", "NC", "buncombe") in padded        # the signature itself


def test_a_row_with_no_county_has_no_parcel_signature_and_still_matches_on_address(docs):
    no_county = L("x.y", None, "6726")
    assert not [s for s in dedupe._strong_sigs(no_county) if s[0] == "p"]
    s = _append(docs, [L("liensnc", None, None, "19 Gosnell Avenue", "29349", state="SC")])
    assert s["added"] == 0 and s["already_on_board"] == 1


def test_board_overlap_uses_the_same_rule():
    rows = [wa._to_dict(b) for b in BOARD]
    cands = [L("counties_nc.nc_columbus_tax", "Columbus", "6726"),                    # other county
             L("counties_nc.nc_columbus_tax", "Columbus", "93422", "87 Ashworth Dr"),  # other house
             L("counties_nc.nc_columbus_tax", "Columbus", "93422", "51 Ashworth Dr")]  # the same
    olog = dedupe.OverlapLog()
    assert rss.board_overlap(cands, iter(rows), olog) == {2: "counties_nc.columbus_gis"}
    assert olog.attach_total == 1 and olog.cross_county == 0


def test_the_parcel_signature_names_the_county():
    a = dedupe._strong_sigs(L("s", "Columbus", "6726"))
    b = dedupe._strong_sigs(L("s", "Beaufort", "6726"))
    assert ("p", "6726", "NC", "columbus") in a and not (a & b)
