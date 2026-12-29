"""R41: a property condition with no evidence is unknown, never shown or scored as fact."""
import importlib.util
import json
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, enrichment_comps as ec
from foreclosure_scraper.condition_evidence import observed_condition, trusted_condition
from foreclosure_scraper.models import Listing
from foreclosure_scraper.valuation import calc

ROOT = Path(__file__).resolve().parents[1]


def _li(**kw):
    base = {"source": "test.src", "state": "NC", "county": "Wake", "listing_type": "tax_lien",
            "source_url": "https://example.invalid/1", "street_address": "1 Test St", "raw": {}}
    base.update(kw)
    return Listing(**base)


@pytest.mark.parametrize("kw", [
    {}, {"year_built": 1900}, {"year_built": 2024}, {"source": "national.distressed"},
    {"description": "Property sold as is, cash only. PAINT SHOP ROAD. Pristine Carpet LLC"},
    {"raw": {"vision": {"condition_tier": "gut", "confidence": "LOW"}}},
])
def test_no_evidence_is_unknown(kw):
    assert ec._condition_tier(_li(**kw)) == (None, None)


def test_evidence_names_its_source():
    assert observed_condition("A fixer-upper", {}) == ("major", "listing-text")
    assert observed_condition(None, {"condition_cama": {"condition": "dilapidated"}}) == ("gut", "cama")
    assert observed_condition("fixer-upper", {"vision": {"condition_tier": "cosmetic",
                              "confidence": "HIGH"}}) == ("cosmetic", "vision-HIGH")


def test_unsourced_stored_tier_is_not_trusted():
    assert trusted_condition({"condition_tier": "gut"}) == (None, None)
    assert trusted_condition({"condition_tier": "gut", "condition_source": "cama"}) == ("gut", "cama")


def test_rehab_fallback_is_labelled_assumed():
    assert calc._condition_to_tier(_li(raw={"condition_tier": "gut"})) == ("moderate", "assumed:default")
    assert calc._condition_to_tier(_li(year_built=1900))[1] == "assumed:age"
    c = calc.compute(_li(living_sqft=1200, raw={"condition_tier": "cosmetic"}))
    assert c.rehab_basis.startswith("assumed:")
    assert any(n.startswith("Rehab is an ASSUMPTION") for n in c.notes)
    c = calc.compute(_li(living_sqft=1200, raw={"condition_tier": "major", "condition_source": "cama"}))
    assert c.rehab_basis == "observed:cama"
    assert not any("ASSUMPTION" in n for n in (c.notes or []))


def _script():
    spec = importlib.util.spec_from_file_location("rcs", ROOT / "scripts" / "repair_condition_source.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_repair_dry_run_apply_and_undo(tmp_path, monkeypatch, capsys):
    m = _script()
    docs, db = tmp_path / "docs", tmp_path / "board.db"
    docs.mkdir()
    rows = [
        _li(street_address="1 A St", raw={"condition_tier": "cosmetic"}),
        _li(street_address="2 B St", raw={"condition_tier": "cosmetic", "condition_source": "vision-HIGH",
                                          "vision": {"condition_tier": "gut", "confidence": "HIGH"}}),
        _li(street_address="3 C St", raw={"foreclosure_sold_comps": [{"condition_tier": "cosmetic"}]}),
    ]
    (docs / "listings.json").write_text(json.dumps([r.model_dump(mode="json") for r in rows]))
    monkeypatch.setenv("BOARD_DB", str(db))
    board_db._BOUND_CACHE.clear()
    board_db.import_from_docs(docs, db)

    def raws():
        return [r["raw"] for r in board_db.iter_records(db)]

    before = raws()
    common = ["--db", str(db), "--docs-dir", str(docs), "--out-dir", str(tmp_path / "undo")]
    assert m.main(common) == 0
    assert raws() == before and not (tmp_path / "undo").exists()
    assert m.main(common + ["--apply"]) == 0
    a, b, c = raws()
    assert "condition_tier" not in a and "condition_source" not in a
    assert (b["condition_tier"], b["condition_source"]) == ("gut", "vision-HIGH")
    assert c["foreclosure_sold_comps"][0]["condition_tier"] is None
    undo = next((tmp_path / "undo").glob("condition_source_undo_*.jsonl"))
    assert m.main(common + ["--undo", str(undo), "--apply"]) == 0
    assert raws() == before
