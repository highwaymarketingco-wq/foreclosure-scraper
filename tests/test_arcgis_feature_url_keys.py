"""One url: key per feature for the three ArcGIS layers that publish one page for every record.

Their unmailable addresses are nulled by the publish step, so every such row used to key as
url:<layer page> and a re-scrape was appended again. The scraper now drops the unmailable
address itself and names the feature in the url.
"""
from __future__ import annotations

import shutil

import pytest

from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.scrapers.counties_generic import arcgis_distress_layers as adl

CASES = {
    "buncombe_landslide_damage": (
        {"location_id": 4411, "full_civic_address": "99999 EXAMPLE RD"},
        {"location_id": 4412, "full_civic_address": "99999 EXAMPLE RD"}),
    "greenville_city_demolition_permits": (
        {"PERMIT_NUM": "TEST-1", "STREETADDRESS": "0   EXAMPLE ST"},
        {"PERMIT_NUM": "TEST-2", "STREETADDRESS": "0   EXAMPLE ST"}),
    "spartanburg_property_cleanup": (
        {"OBJECTID": 17, "Match_addr": "x=1.5, y=2.5"},
        {"OBJECTID": 18, "Match_addr": "x=1.5, y=2.5"}),
}
LAYERS = {l.slug: l for l in adl.LAYERS}


@pytest.mark.parametrize("slug", sorted(CASES))
def test_address_less_features_get_distinct_and_stable_keys(slug):
    lay = LAYERS[slug]
    a, b = (adl._to_listing(x, lay) for x in CASES[slug])
    again = adl._to_listing(CASES[slug][0], lay)
    assert a.street_address is None
    assert a.dedupe_key().startswith("url:") and "#rec=" in a.dedupe_key()
    assert a.dedupe_key() != b.dedupe_key()
    assert a.dedupe_key() == again.dedupe_key()
    # the county's own text is kept
    assert CASES[slug][0][lay.situs] in a.raw["arcgis_distress"].values()


@pytest.mark.parametrize("slug", sorted(CASES))
def test_a_real_address_is_kept_and_keys_the_row(slug):
    lay = LAYERS[slug]
    li = adl._to_listing({**CASES[slug][0], lay.situs: "12 Example St"}, lay)
    assert li.street_address == "12 Example St"
    assert li.dedupe_key().startswith("addr:")


def test_a_row_without_a_feature_id_is_left_as_it_was():
    lay = LAYERS["spartanburg_property_cleanup"]
    li = adl._to_listing({"Match_addr": "x=1.5, y=2.5"}, lay)
    assert li.source_url == (lay.source_page or lay.url)
    assert li.street_address == "x=1.5, y=2.5"


@pytest.mark.parametrize("slug", sorted(CASES))
def test_appending_the_same_scrape_again_adds_nothing(slug, tmp_path):
    lay = LAYERS[slug]
    docs = tmp_path / "docs"
    docs.mkdir()

    def scrape():
        return [adl._to_listing(x, lay) for x in CASES[slug]]

    wa.append_new_rows(scrape(), {"by_state": {}}, docs_dir=docs)
    assert len(list(wa._iter_board_records(docs, files_only=True))) == 2
    wa.append_new_rows(scrape(), {"by_state": {}}, docs_dir=docs)
    rows = list(wa._iter_board_records(docs, files_only=True))
    assert len(rows) == 2
    assert len({r["source_url"] for r in rows}) == 2


@pytest.mark.parametrize("slug", sorted(CASES))
def test_a_copy_stored_under_the_old_page_url_is_not_added_again(slug, tmp_path):
    """Rows already on the boards are not re-keyed; the feature id still recognises them."""
    lay = LAYERS[slug]
    docs = tmp_path / "docs"
    docs.mkdir()
    old = adl._to_listing(CASES[slug][0], lay)
    old.source_url = lay.source_page or lay.url
    wa.append_new_rows([old], {"by_state": {}}, docs_dir=docs)
    wa.append_new_rows([adl._to_listing(CASES[slug][0], lay)], {"by_state": {}}, docs_dir=docs)
    assert len(list(wa._iter_board_records(docs, files_only=True))) == 1
