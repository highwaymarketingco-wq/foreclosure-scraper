"""Row identity (2026-12-23). A constant source URL, a road name with no house number and a
placeholder case number are not identities. On the board, one PTS Cloud URL keyed 11,029 rows
of seven counties and one Guilford tax record was copied onto all of them; 'falls st' and
'mount vernon church rd' carried one record's skip trace, phone and outreach letter across 15
and 26 properties; the case number 2026CP1006378 sat on 1,588 Charleston court rows."""
import pytest

from foreclosure_scraper import board_db, dedupe, web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType, addr_has_house_number, record_url

PAGE = "https://bcpwa.ncptscloud.com/"


def L(**kw):
    base = dict(source="counties_nc.nc_ptscloud_delinquent_tax", source_url=PAGE,
                listing_type=ListingType.TAX_LIEN, state="NC", county="Guilford", raw={})
    base.update(kw)
    return Listing(**base)


# ---- keys ------------------------------------------------------------------------------------

def test_record_url_gives_each_record_of_one_page_its_own_key():
    a = L(source_url=record_url(PAGE, "Guilford", "179688"), owner_name="RODRIGUEZ, MIGUEL")
    b = L(source_url=record_url(PAGE, "Madison", "597"), county="Madison", owner_name="REDMON, J. H.")
    assert a.dedupe_key() != b.dedupe_key()
    assert a.dedupe_key().startswith("url:") and a.source_url.startswith(PAGE)


def test_record_url_is_stable_for_a_repeat_scrape_and_bare_without_an_id():
    assert record_url(PAGE, "Guilford", "179688") == record_url(PAGE, "Guilford", " 179688 ")
    assert record_url(PAGE, None, "") == PAGE


def test_the_house_number_key_rule_is_held_off_until_stored_keys_are_refreshed():
    """2026-12-23: the rule changes what a row's key computes to, and stored keys of existing
    rows were not refreshed, so by-key patches missed them. Off by default until they are."""
    from foreclosure_scraper import models
    assert models.KEY_NEEDS_HOUSE_NUMBER is False
    a = L(street_address="FALLS ST", county="Cleveland", source_url="https://x.test/a")
    assert a.dedupe_key() == "addr:falls st|NC:cleveland"


def test_a_road_name_with_no_house_number_is_not_an_address_key(monkeypatch):
    from foreclosure_scraper import models
    monkeypatch.setattr(models, "KEY_NEEDS_HOUSE_NUMBER", True)
    a = L(street_address="FALLS ST", county="Cleveland", source_url="https://x.test/a")
    b = L(street_address="FALLS ST", county="Cleveland", source_url="https://x.test/b")
    assert not a.dedupe_key().startswith("addr:")
    assert a.dedupe_key() != b.dedupe_key()


def test_a_house_numbered_address_still_keys_and_matches():
    a = L(street_address="12 Falls St", county="Cleveland", source_url="https://x.test/a")
    b = L(street_address="12 FALLS STREET", county="Cleveland", source_url="https://x.test/b")
    assert a.dedupe_key() == b.dedupe_key() == "addr:12 falls st|NC:cleveland"
    assert not addr_has_house_number("0 FALLS ST") and not addr_has_house_number("HWY 28")


def test_road_name_rows_share_no_strong_signature_but_numbered_ones_do():
    a = L(street_address="MOUNT VERNON CHURCH RD", county="Lincoln", zip_code="28092")
    b = L(street_address="MOUNT VERNON CHURCH RD", county="Lincoln", zip_code="28092")
    assert not {s for s in dedupe._strong_sigs(a) if s[0] in ("a", "s")}
    n1 = L(street_address="19 Gosnell Ave", county="Spartanburg", state="SC", zip_code="29349")
    n2 = L(street_address="19 Gosnell Ave", county="Spartanburg", state="SC")
    assert dedupe._strong_sigs(n1) & dedupe._strong_sigs(n2)
    assert dedupe._strong_sigs(a) is not None and b is not None


# ---- one URL, two records ----------------------------------------------------------------------

def test_url_match_fails_closed_when_an_owner_is_missing():
    named = L(owner_name="RODRIGUEZ, MIGUEL")
    assert dedupe.url_key_conflict(named, L(owner_name=None)) == "url_unnamed"
    assert dedupe.url_key_conflict(L(owner_name=None), L(owner_name=None)) == "url_unnamed"
    assert dedupe.url_key_conflict(named, L(owner_name="rodriguez, miguel")) is None
    assert dedupe.url_key_conflict(named, L(owner_name="REDMON, J. H.")) == "url_owner"


def test_url_match_without_owners_still_folds_one_docket():
    a = L(owner_name=None, case_number="26-31401", defendant="Atiya Muhammad")
    b = L(owner_name=None, case_number="26-31401", defendant="Atiya Muhammad")
    assert dedupe.url_key_conflict(a, b) is None


# ---- patches ---------------------------------------------------------------------------------

def test_weak_key_forms():
    assert wa._is_weak_identity_key("addr:falls st|28150")           # road name, even with a zip
    assert wa._is_weak_identity_key("addr:12 falls st|NC:cleveland")  # county-wide
    assert not wa._is_weak_identity_key("addr:12 falls st|28150")
    assert wa._is_weak_identity_key("url:" + PAGE)


@pytest.fixture(params=["files", "database"])
def docs(request, tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear(); wa._LOAD_STAMPS.clear()
    d = tmp_path / "docs"; d.mkdir()
    rows = [Listing(source="national.sc_public_index", source_url=f"https://publicindex.test/{i}",
                    listing_type=ListingType.LIS_PENDENS, state="SC", county="Charleston",
                    case_number="2026CP1006378", defendant=f"Party {i}", raw={}) for i in range(5)]
    rows += [Listing(source="s.one", source_url=f"https://s.test/{i}", listing_type=ListingType.TAX_LIEN,
                     state="SC", county="Charleston", parcel_id="1234567890", raw={}) for i in range(2)]
    wa.write_artifact(rows, {"notes": "seed"}, docs_dir=d)
    if request.param == "database":
        monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
        board_db.import_from_docs(d, tmp_path / "board.db")
    yield d
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear()


CASE = "case:SC:charleston:2026cp1006378"
PARCEL = "parcel:SC:charleston:1234567890"


def test_a_patch_is_refused_on_a_placeholder_case_key_with_letters(docs):
    s = wa.patch_existing_rows({CASE: {"raw": {"comps": [1]}}}, {"notes": "t"}, docs_dir=docs)
    assert s["unsafe_identity_skipped"] == [CASE] and not s["written"]


def test_the_cap_can_be_lifted_by_name_and_two_copies_of_a_parcel_still_patch(docs):
    s = wa.patch_existing_rows({PARCEL: {"raw": {"x": 1}}}, {"notes": "t"}, docs_dir=docs)
    assert s["applied"] == 2 and s["unsafe_identity_skipped"] == []
    s = wa.patch_existing_rows({CASE: {"raw": {"x": 1}}}, {"notes": "t"}, docs_dir=docs,
                               allow_wide_keys={CASE})
    assert s["applied"] == 5


# ---- append: one roll page, many records --------------------------------------------------------

@pytest.fixture(params=["files", "database"])
def roll(request, tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear(); wa._LOAD_STAMPS.clear()
    d = tmp_path / "docs"; d.mkdir()
    seed = [L(owner_name="RODRIGUEZ, MIGUEL", description="RODRIGUEZ - Guilford NC delinquent tax"),
            L(owner_name=None, description="cleanup case 17", source="s.cleanup",
              source_url="https://county.test/")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=d)
    if request.param == "database":
        monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
        board_db.import_from_docs(d, tmp_path / "board.db")
    yield d
    board_db._BOUND_CACHE.clear(); board_db._SEEN_SEQ.clear()


def test_a_new_record_of_a_roll_page_lands_and_a_repeat_is_skipped(roll):
    new = L(owner_name="REDMON, J. H.", county="Madison", description="REDMON - Madison NC delinquent tax")
    again = L(owner_name="RODRIGUEZ, MIGUEL", description="RODRIGUEZ - Guilford NC delinquent tax")
    s = wa.append_new_rows([new, again], {"notes": "t"}, docs_dir=roll)
    assert s["added"] == 1 and s["already_on_board"] == 1


def test_ownerless_rows_of_one_page_match_only_when_every_field_agrees(roll):
    other = L(owner_name=None, description="cleanup case 18", source="s.cleanup",
              source_url="https://county.test/")
    same = L(owner_name=None, description="cleanup case 17", source="s.cleanup",
             source_url="https://county.test/")
    s = wa.append_new_rows([other, same], {"notes": "t"}, docs_dir=roll)
    assert s["added"] == 1 and s["already_on_board"] == 1
