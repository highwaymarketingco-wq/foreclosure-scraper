"""A deed-office search by owner name is a candidate, not a finding about the parcel
(decision 2026-12-23): it is stored in raw['rod_candidates'], and raw['rod'] keeps only an
instrument whose book and page equal the row's own deed reference."""
import importlib.util
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from foreclosure_scraper import rod_binding as rb
from foreclosure_scraper.enrichment_derivation_flags import _free_and_clear, _unreleased_mortgage
from foreclosure_scraper.models import Listing
from foreclosure_scraper.rod.classify import is_stale, rod_age_days

REPO = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 23)


def summary(source="cchs_rod"):
    return {"instrument_count": 3, "kinds": {"DEED": 2, "DEED OF TRUST": 1}, "has_mortgage": True,
            "has_adverse_lien": False, "mortgage_count": 1, "open_mortgages_est": 1, "source": source,
            "fetched_at": "2026-12-23T10:00:00+00:00",
            "instruments": [
                {"date": "2019-04-02", "type": "DEED", "grantee": "SMITH, JOHN", "book": "0140-R", "page": "012"},
                {"date": "2019-04-02", "type": "DEED OF TRUST", "grantor": "SMITH, JOHN", "book": "141", "page": "77"},
                {"date": "2003-01-09", "type": "DEED", "grantee": "SMITH, JOHN", "book": "88", "page": "5"}]}


def row(**raw):
    return Listing(source="counties_nc.test_tax", source_url="https://example.test/tax", listing_type="tax_lien",
                   state="NC", county="Lincoln", parcel_id="12345", owner_name="SMITH JOHN", raw=raw)


def test_book_and_page_compare_without_punctuation_or_leading_zeros():
    assert rb.book_page("0140-R", "012") == rb.book_page("140R", "12")
    assert rb.book_page("", "12") is None and rb.book_page("140", None) is None


def test_a_name_search_with_no_deed_reference_on_the_row_is_only_a_candidate():
    li = row()
    assert rb.store_name_search(li, summary(), TODAY) is None
    assert "rod" not in li.raw
    c = li.raw["rod_candidates"]
    assert c["instrument_count"] == 3 and c["has_mortgage"] is True
    assert c["reason"] == rb.NAME_ONLY_REASON and c["withheld_on"] == "2026-12-23"
    assert li.raw["rod_unconfirmed"] == {"note": rb.UNCONFIRMED_NOTE, "has_mortgage": True,
                                         "has_adverse_lien": False, "on": "2026-12-23"}


def test_only_the_instrument_matching_the_parcels_deed_reference_is_kept():
    li = row(county_deed_ref={"book": "140R", "page": "12"})
    bound = rb.store_name_search(li, summary(), TODAY)
    assert li.raw["rod"] is bound and rb.is_bound_only(bound)
    assert [i["book"] for i in bound["instruments"]] == ["0140-R"]
    assert bound["instruments"][0]["bound_by"] == rb.BOUND_BY
    # the counts and mortgage fields describe the whole name search, not this deed
    for k in ("instrument_count", "has_mortgage", "open_mortgages_est", "mortgage_count", "kinds"):
        assert k not in bound
    assert len(li.raw["rod_candidates"]["instruments"]) == 3


def test_a_bound_deed_is_kept_only_when_the_rows_owner_is_the_buyer():
    li = row(county_deed_ref={"book": "140R", "page": "12"})
    assert rb.store_name_search(li, summary(), TODAY)["instruments"][0]["owner_side"] == "grantee"
    sold = {"grantor": "SMITH, JOHN A", "grantee": "JONES, MARY"}
    assert rb.owner_side("SMITH JOHN", sold) == "grantor"
    assert rb.owner_side("SMITH JOHN", {"grantor": "SMITH, JOHN", "grantee": "SMITH, MARY"}) == "grantor"
    assert rb.owner_side("SMITH JOHN WESLEY HEIRS", {"grantor": "SMITH GENEVA", "grantee": "SMITH JOHN WELSEY"}) == "grantee"
    assert rb.owner_side("SMITH JOHN", {"grantor": "SMITH, JOHN", "grantee": "SMITH, JOHN; SMITH, MARY"}) == "both"
    assert rb.owner_side("SMITH JOHN", {"grantor": "DOE, A", "grantee": "ROE, B"}) == "neither"
    # the parcel's latest deed conveys AWAY from the row's owner: not kept, noted in the candidates
    away = summary()
    away["instruments"][0].update(grantor="SMITH, JOHN", grantee="JONES, MARY")
    stale = row(county_deed_ref={"book": "140R", "page": "12"})
    assert rb.store_name_search(stale, away, TODAY) is None and "rod" not in stale.raw
    note = stale.raw["rod_candidates"]["bound_not_kept"]
    assert note["note"] == rb.NOT_KEPT_NOTE and note["instruments"][0]["owner_side"] == "grantor"


def test_the_deed_reference_is_read_from_each_place_a_row_carries_it():
    assert rb.row_deed_refs({"gis_attrs_full": {"txt_deedbook": "141", "txt_deedpage": "77"}}) == {("141", "77")}
    assert rb.row_deed_refs({"gis": {"deed_book": "88", "deed_page": "0005"}}) == {("88", "5")}
    assert rb.row_deed_refs({"gis": "not a dict"}) == set() and rb.row_deed_refs(None) == set()


def test_an_older_whole_block_is_cleared_and_another_writers_block_is_left():
    old = row(rod=summary())
    rb.store_name_search(old, summary(), TODAY)
    assert old.raw["rod"] is None            # explicit None: a merge patch cannot delete by omission
    scraped = {"doc_type": "NOTICE OF FORECLOSURE", "grantor": "SMITH", "grantee": "BANK"}
    other = row(rod=dict(scraped), county_deed_ref={"book": "140R", "page": "12"})
    assert rb.store_name_search(other, summary(), TODAY) is None
    assert other.raw["rod"] == scraped and "rod_candidates" in other.raw


def test_a_searched_row_is_not_searched_again_and_its_age_comes_from_the_candidates():
    li = row()
    assert not rb.name_search_done(li.raw)
    rb.store_name_search(li, summary(), TODAY)
    assert rb.name_search_done(li.raw)
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    assert rod_age_days(li, now) == 1.0
    assert not is_stale(li, now, hot_days=2, base_days=7) and is_stale(li, now, hot_days=0.5, base_days=0.5)
    assert rod_age_days(row(), now) is None


def test_the_backfill_patch_carries_the_candidates_and_never_a_whole_block():
    plain, bound, cleared = row(), row(county_deed_ref={"book": "140R", "page": "12"}), row(rod=summary())
    for li in (plain, bound, cleared):
        rb.store_name_search(li, summary(), TODAY)
    assert set(rb.name_search_patch(plain.raw)) == {"rod_candidates", "rod_unconfirmed"}
    assert rb.is_bound_only(rb.name_search_patch(bound.raw)["rod"])
    assert rb.name_search_patch(cleared.raw)["rod"] is None
    assert rb.name_search_patch(row().raw) is None            # not searched: nothing to send
    scraped = row(rod={"doc_type": "NOTICE"})
    rb.store_name_search(scraped, summary(), TODAY)
    assert "rod" not in rb.name_search_patch(scraped.raw)


def test_no_mortgage_flag_comes_from_candidates_or_from_a_bound_only_block():
    li = row(county_deed_ref={"book": "88", "page": "5"})
    free = summary()
    free.update(has_mortgage=False, open_mortgages_est=0, mortgage_count=0)
    rb.store_name_search(li, free, TODAY)
    assert rb.is_bound_only(li.raw["rod"])
    assert _free_and_clear(li) is None and _unreleased_mortgage(li) is None
    only_candidates = row()
    rb.store_name_search(only_candidates, summary(), TODAY)
    assert _free_and_clear(only_candidates) is None and _unreleased_mortgage(only_candidates) is None


def test_render_sources_count_as_name_searches():
    assert rb.is_name_search_block({"source": "nc_render:logan"})
    assert rb.is_name_search_block({"source": "gaston_rod"})
    assert not rb.is_name_search_block({"source": "gaston_rod", "scope": rb.BOUND_SCOPE})
    assert not rb.is_name_search_block({"doc_type": "DEED"})


# ---------------------------------------------------------------- VM patch sync

def _sync():
    spec = importlib.util.spec_from_file_location("sync_vm_patch_exports_t", REPO / "scripts" / "sync_vm_patch_exports.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_a_vm_patch_cannot_put_back_a_whole_name_search_block():
    sync = _sync()
    patches = {"k1": {"raw": {"rod": summary("gaston_rod"), "comps": {"n": 4}}},
               "k2": {"raw": {"rod": summary()}},                       # nothing else: dropped whole
               "k3": {"raw": {"rod": {"source": "cchs_rod", "scope": rb.BOUND_SCOPE, "instruments": []}}},
               "k4": {"raw": {"rod": None, "rod_candidates": summary()}},
               "k5": {"raw": {"comps": {"n": 1}}, "price": 5}}
    out, dropped = sync.drop_withheld(patches, lambda key: [])
    assert out["k1"] == {"raw": {"comps": {"n": 4}}} and "k2" not in out
    assert out["k3"] == patches["k3"] and out["k4"] == patches["k4"] and out["k5"] == patches["k5"]
    assert dropped == Counter({"rod (whole name-search block)": 2})


def test_a_vm_patch_cannot_put_back_a_field_withdrawn_here():
    sync = _sync()
    here = {"withdrawn": [{"storm_damage_candidates": {"record": 1}, "owner_phone_candidates": {"p": 1}}],
            "live": [{"storm_damage": {"level": "major"}, "owner_mailing": {"mailing": "1 A ST"},
                      "owner_mailing_candidates": {"mailing": "old"}}],
            "none": []}
    upd = {"raw": {"storm_damage": {"level": "major"}, "owner_phone": {"phone": "x"},
                   "owner_mailing": {"mailing": "2 B ST"}, "gis": {"acres": 1}}, "price": 9}
    out, dropped = sync.drop_withheld({k: upd for k in here}, lambda key: here[key])
    assert out["withdrawn"] == {"price": 9, "raw": {"owner_mailing": {"mailing": "2 B ST"}, "gis": {"acres": 1}}}
    assert out["live"] == upd and out["none"] == upd
    assert dropped == Counter({"storm_damage (withdrawn here)": 1, "owner_phone (withdrawn here)": 1})


def test_a_patch_without_withheld_fields_is_not_looked_up():
    sync = _sync()

    def lookup(key):
        raise AssertionError("no lookup expected")
    patches = {"k": {"raw": {"comps": {"n": 2}}}}
    assert sync.drop_withheld(patches, lookup) == (patches, Counter())


def test_the_unconfirmed_marker_is_published_and_the_candidates_are_not():
    from pathlib import Path
    from foreclosure_scraper import web_artifact as wa
    assert wa.RAW_KEEP["rod_unconfirmed"] == "*" and "rod_candidates" not in wa.RAW_KEEP
    assert wa._SLIM_RAW["rod_unconfirmed"] == ("has_mortgage", "has_adverse_lien")
    docs = Path(wa.__file__).resolve().parents[2] / "docs"
    js = (docs / "dashboard.js").read_text()
    assert 'rod_unconfirmed: ["has_mortgage", "has_adverse_lien"]' in js           # the phone projection
    assert 'contact === "mortgage_unconfirmed"' in js
    assert 'rodU.has_mortgage ? "unconfirmed"' in js                                 # the export says unconfirmed
    assert 'rod.has_mortgage ? "yes" : (rodU' in js                                  # never "yes" from a name search
    assert 'value="mortgage_unconfirmed"' in (docs / "index.html").read_text()
    assert "rod_candidates" not in js
