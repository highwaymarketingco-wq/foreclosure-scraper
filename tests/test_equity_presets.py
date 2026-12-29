"""lead_settings.py and equity_labels.py (burndown R12, R13)."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from foreclosure_scraper import equity_labels as L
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
