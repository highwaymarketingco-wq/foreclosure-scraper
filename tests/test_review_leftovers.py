import importlib.util
from pathlib import Path

from foreclosure_scraper.models import Listing

_ROOT = Path(__file__).resolve().parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"review_{name}", _ROOT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(**kw):
    base = {"source": "s", "source_url": "https://example.test/1", "listing_type": "tax_lien", "state": "NC"}
    return Listing(**dict(base, **kw))


def test_newest_year_comes_from_the_confirmed_check_when_there_is_one():
    sync = _load("tax_label_sync")
    for key in ("delinquent_by_year", "late_years_owed"):
        raw = {"tax_owed": {"delinquent_years": [2025]},
               "verification": [{"signal": "tax_lien", "verdict": "confirmed", "evidence": {key: {"2019": 5.0}}}]}
        assert sync.newest_unpaid_year(_row(raw=raw)) == 2019
    assert sync.newest_unpaid_year(_row(raw={"tax_owed": {"delinquent_years": [2025]}})) == 2025


def test_a_roll_naming_the_owners_heirs_holds_the_relabel():
    sync = _load("tax_label_sync")
    named = _row(owner_name="SAMPLE PAT", raw={"county_tax_roll": {"owner": "SAMPLE PAT HEIRS"}})
    other = _row(owner_name="SAMPLE PAT", raw={"county_tax_roll": {"owner": "DIFFERENT LEE HEIRS"}})
    assert sync.scope_guard_reason(named) == "heirs or estate named on the roll"
    assert sync.scope_guard_reason(other) == ""


def test_restamp_finds_a_no_bill_answer_before_and_after_scoring():
    restamp = _load("restamp_after_read_fixes")
    for verdict in ("stale", "unconfirmed"):
        rec = {"raw": {"verification": [{"signal": "tax_lien", "verdict": verdict,
                                         "evidence": {"reason": "no_record"}}]}}
        assert restamp.why_affected(rec) == "tax: no_record"
