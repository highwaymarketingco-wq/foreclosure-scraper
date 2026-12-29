"""lead_settings.py and equity_labels.py (burndown R12, R13)."""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, equity_labels as L
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.lead_settings import SETTINGS, value
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.valuation import calc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import apply_equity_presets as apply  # noqa: E402


def _li(owner, **raw):
    return Listing(source="counties_nc.test", source_url="https://example.invalid/1",
                   listing_type=ListingType.TAX_LIEN, state="NC", county="Wake",
                   owner_name=owner, raw=raw)


def test_every_setting_says_whose_it_is():
    assert all(s.whose and s.status in ("decided", "proposal", "board") for s in SETTINGS.values())
    assert value("resale_pct_of_as_is") == calc.AS_IS_RESALE_PCT == 0.85
    assert value("selling_cost_pct") == calc.SELLING_PCT


def test_value_floor_label():
    assert L.value_floor_fields(79_999) == {"under_value_floor": True, "value_floor": 80_000}
    assert L.value_floor_fields(80_000) == {} == L.value_floor_fields(None)


def test_per_owner_even_split_upper_limit_and_unknown():
    two = L.per_owner_fields(_li("DOE JANE; ROE JOHN"), 120_000)
    assert (two["owners_named"], two["owners_complete"], two["per_owner_as_is"]) == (2, True, 60_000)
    etal = L.per_owner_fields(_li("DOE JANE ET AL"), 40_000)
    assert etal["per_owner_note"] == L.NOTE_AT_MOST and etal["under_per_owner_caution"]
    heirs = L.per_owner_fields(_li("DOE JANE HEIRS"), 200_000)
    assert heirs["per_owner_as_is"] is None and heirs["per_owner_note"] == L.NOTE_HEIRS_UNKNOWN
    company = L.per_owner_fields(_li("SMITH & SONS LLC"), 200_000)
    assert company["owners_complete"] and company["per_owner_as_is"] == 200_000
    assert L.per_owner_fields(_li("DOE JANE"), None) == {}


def test_spread_label_needs_a_recorded_debt_or_a_low_value():
    li = _li("DOE JANE")
    assert "under_spread_floor" not in L.per_owner_fields(li, 30_000, 200_000, False)
    assert L.per_owner_fields(li, 30_000, 200_000, True)["under_spread_floor"]
    assert L.per_owner_fields(li, 30_000, 45_000, False)["under_spread_floor"]


def test_apply_reprices_resale_and_is_idempotent():
    row = _li("DOE JANE", calc={"as_is_value": 9_000.0, "offer_target": 2_700.0,
                                "est_resale_as_is": 8_100.0, "est_gross_margin": 400.0,
                                "deal_status": "GREAT", "arv_expected": 50_000.0},
              equity={"value_as_is": 6_000.0, "pct_as_is": 0.667, "payoff_estimate_as_is": 3_000.0,
                      "value": 47_000.0},
              ).model_dump(mode="json")
    plan = apply.plan_row(json.dumps(row), Counter())
    c, e = plan["calc"][0], plan["equity"][0]
    assert (c["est_resale_as_is"], c["est_gross_margin"], c["deal_status"]) == (7_600.0, -100.0, "PASS")
    assert c["arv_expected"] == 50_000.0 and c["under_value_floor"]
    assert e["value"] == 47_000.0 and e["per_owner_as_is"] == 6_000
    row["raw"].update(calc=c, equity=e)
    assert apply.plan_row(json.dumps(row), Counter()) == {}
    assert plan["calc"][1]["est_resale_as_is"] == 8_100.0      # undo keeps the old figure
    assert "under_value_floor" in plan["calc"][2]


@pytest.mark.parametrize("owner, n", [
    ("DOE JANE (JTWROS) ROE JOHN (JTWROS)", 2),
    ("DOE JANE A (JTWROS) ROE JOHN (JTW", 2),
    ("DOE JANE/ROE JOHN", 2),
    ("DOE JANE+JOHN", 2),
    ("DOE JANE A & JOHN B", 2),
    ("DOE JANE &amp; JOHN", 2),
    ("DOE, JANE A & ROE, JOHN", 2),
])
def test_joined_names_are_separate_owners(owner, n):
    assert L.owners_on_row(_li(owner))[0] == n


@pytest.mark.parametrize("owner", [
    "DOE, JANE, ROE, JOHN", "DOE JANE &", "DOE JANE (JTWROS)", "DOE JANE H/W",
    "DOE JANE & ROE JOHN", "DOE JANE/ETAL",
])
def test_a_list_that_may_be_short_gives_an_upper_limit(owner):
    f = L.per_owner_fields(_li(owner), 120_000)
    assert not f["owners_complete"] and f["per_owner_note"] == L.NOTE_AT_MOST


def test_other_role_and_care_of_entries_are_not_owners():
    heirs = {"heir_names": [
        {"raw": "DOE JANE HEIRS", "name": "DOE JANE", "role": "heir"},
        {"raw": "ROE JOHN", "name": "ROE JOHN", "role": "other"},
        {"raw": "C/O POE ANN", "name": "C/O POE ANN", "role": "other"}]}
    li = _li("DOE JANE HEIRS; ROE JOHN; C/O POE ANN", heir_estate=heirs)
    assert L.owners_on_row(li) == (1, False, True)
    assert L.per_owner_fields(li, 90_000)["per_owner_note"] == L.NOTE_HEIRS_UNKNOWN
    for owner in ("DOE JANE C/O ROE JOHN", "DOE JANE; % ROE JOHN", "DOE JANE; C/O ROE JOHN"):
        assert L.owners_on_row(_li(owner))[0] == 1


@pytest.mark.parametrize("owner", [
    "DOE JANE LIFE ESTATE", "DOE JANE (LE)", "DOE JANE (L-EST)", "DOE JANE L/E",
    "DOE JANE LIFE ESTATE; ROE JOHN REMAINDER",
])
def test_life_estate_owner_is_not_the_full_equity_owner(owner):
    f = L.per_owner_fields(_li(owner), 120_000)
    assert f["per_owner_as_is"] is None and f["per_owner_note"] == L.NOTE_LIFE_ESTATE
    assert not f["owners_complete"] and "under_per_owner_caution" not in f


@pytest.mark.parametrize("owner, n", [
    ("ACME HOLDINGS LLC ET AL", 1),
    ("SMITH & SONS LLC ET AL", 1),
    ("ACME LLC H/W", 1),
    ("ACME LLC (JTWROS)", 1),
    ("ACME LLC (JTWROS) DOE JANE (JTWROS)", 2),
    ("ACME LLC LIFE ESTATE", 1),
    ("ACME LLC & DOE JANE", 2),
    ("DOE JANE A & ACME L.L.C.", 2),
    ("DOE, JANE & ACME LLC", 2),
    ("ACME PROPERTIES AND DOE JANE Q", 2),
    ("DOE JANE & ACME LLC", 1),                      # reads like a company's own name
    ("ACME PROPERTIES AND DOE JANE", 1),
    ("U S FIDELITY & GUARANTY CO", 1),
    ("ACME LLC/BETA INC", 2),
])
def test_company_shortcut_keeps_the_other_owners(owner, n):
    got, complete, _ = L.owners_on_row(_li(owner, entity_type="entity"))
    assert (got, complete) == (n, False)


@pytest.mark.parametrize("owner", [
    "ACME LLC", "SMITH & SONS LLC", "SMITH AND WESSON LLC", "DOE BUILDING AND SUPPLY CO",
    "JOHN & JANE DOE LLC", "ACME LLC C/O DOE JANE", "SOUTHERN LIFE INSURANCE CO",
    "BAR & GRILL INC", "A R & R INVESTMENTS LLC",
    "ACME P&W II, LLC", "ACME INC/A OHIO CORP",
])
def test_one_company_is_still_one_complete_owner(owner):
    assert L.owners_on_row(_li(owner, entity_type="entity")) == (1, True, False)


@pytest.mark.parametrize("owner", [
    "DOE JANE LIFE", "DOE JANE LIFE ESTAT", "DOE JANE LIFE ESTA", "DOE JANE LIFE ES",
    "DOE JANE LIFE ONLY", "DOE JANE (LIFE", "DOE JANE LIFE ES; ROE JOHN",
])
def test_a_cut_off_life_estate_ending_is_a_life_estate(owner):
    f = L.per_owner_fields(_li(owner), 120_000)
    assert f["per_owner_note"] == L.NOTE_LIFE_ESTATE and not f["owners_complete"]


@pytest.mark.parametrize("owner", [
    "SOUTHERN LIFE", "WORD OF LIFE", "ABUNDANT NEW LIFE", "ACME LLC LIFE",
    "FIRST BAPTIST CHURCH WAY OF LIFE", "DOE JANE LIFESTYLE",
])
def test_a_name_ending_in_life_is_not_a_life_estate(owner):
    assert not L.life_estate_on_row(_li(owner))


def test_undo_puts_the_stored_blocks_back(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    calc_block = {"as_is_value": 9_000.0, "offer_target": 2_700.0, "est_resale_as_is": 8_100.0,
                  "est_gross_margin": 400.0, "deal_status": "GREAT"}
    equity = {"value_as_is": 6_000.0, "pct_as_is": 0.667, "payoff_estimate_as_is": 3_000.0}
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([_li("DOE JANE", calc=calc_block, equity=equity)], {"notes": "seed"},
                      docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs)
    monkeypatch.setattr(apply, "ROOT", tmp_path)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

    def blocks():
        raw = next(board_db.iter_records())["raw"]
        return raw["calc"], raw["equity"]

    before = blocks()
    log = tmp_path / "undo.jsonl"
    _counts, n = apply.run(con, log)
    assert n == 1 and blocks() != before and blocks()[1]["per_owner_as_is"] == 6_000
    apply.undo(con, log)
    assert blocks() == before
    board_db._BOUND_CACHE.clear()


@pytest.mark.parametrize("name", ["DOE JANE SURVIVORSHIP", "DOE JANE ETALS", "DOE JANE ET ALS",
                                  "ACME LLC AND WIFE", "ACME LLC & SPOUSE", "ACME LLC H&W",
                                  "ACME LLC SURVIVORSHIP", "DOE JANE - LE"])
def test_more_owner_wording_is_never_a_complete_list(name):
    from foreclosure_scraper.equity_labels import _MORE_OWNERS_RE
    assert _MORE_OWNERS_RE.search(name)
