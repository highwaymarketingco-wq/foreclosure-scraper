import importlib.util
from datetime import date
from pathlib import Path

from foreclosure_scraper.models import Listing

_P = Path(__file__).resolve().parents[1] / "scripts" / "tax_label_sync.py"
_spec = importlib.util.spec_from_file_location("tax_label_sync_careful_t", _P)
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)
TODAY = date(2026, 12, 29)


def row(state="NC", years=(2025,), **raw):
    return Listing(source="s", source_url="https://example.test/1", listing_type="tax_lien", state=state,
                   county="Test", parcel_id="1", raw=dict({"tax_owed": {"delinquent_years": list(years)}}, **raw))


def hold(li, cur="tax_lien", want="tax_one_year_late", was="tax_lien", kind="one_year_late"):
    return T.careful_hold(li, cur, want, was, kind, TODAY)


def test_a_plain_recent_one_year_balance_moves():
    assert hold(row()) == ""


def test_scope_guard_and_old_single_year_are_held():
    assert hold(row(heir_estate={"x": 1}))
    assert hold(row(distress_stack={"signals": ["estate_lead"]}))
    assert hold(row(life_events=[{"type": "deceased"}]))
    assert hold(row(years=(2022,)))


def test_a_restore_needs_two_years_except_a_confirmed_sc_row():
    kw = {"cur": "tax_one_year_late", "want": "tax_lien"}
    assert hold(row(), kind="years_unknown", **kw)
    assert not hold(row(), kind="2_to_4_years", **kw)
    confirmed = [{"signal": "tax_lien", "verdict": "confirmed"}]
    assert not hold(row(state="SC", verification=confirmed), kind="not_due", **kw)
    assert hold(row(verification=confirmed), kind="not_due", **kw)
