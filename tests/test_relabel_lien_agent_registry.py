"""scripts/relabel_lien_agent_registry.py: which lien-agent registry rows keep the tax lien type
(owner decision 2026-12-24: only rows carrying a real county tax record)."""
import importlib.util
import sys
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "scripts" / "relabel_lien_agent_registry.py"
_spec = importlib.util.spec_from_file_location("relabel_lien_agent_registry", _p)
R = importlib.util.module_from_spec(_spec); sys.modules["relabel_lien_agent_registry"] = R
_spec.loader.exec_module(R)


def test_a_filing_with_no_tax_record_is_relabelled():
    assert R.keep_reason({}) is None
    assert R.keep_reason({"liensnc": {"entry": "1"}, "tax_owed_removed": {"removed_balance": 10}}) is None


def test_a_block_that_only_says_nothing_was_found_is_not_a_tax_record():
    assert R.keep_reason({"ustaxdata_delinquent_tax": {"status": "no_record", "checked_at": "x"}}) is None
    assert R.keep_reason({"ustaxdata_delinquent_tax": {"status": "name_search_unconfirmed"}}) is None
    assert R.keep_reason({"two_year_delinquent": {"is_two_year_plus": False, "years": [], "source": "s"}}) is None
    assert R.keep_reason({"tax_aging_surfaced": {"status": "current"}}) is None
    assert R.keep_reason({"davie_delinquent_tax": {"fetched_at": "x"}}) is None


def test_a_county_record_of_unpaid_tax_keeps_the_type():
    assert R.keep_reason({"ustaxdata_delinquent_tax": {"bills": [{"year": 2024}]}}) == "county tax block"
    assert R.keep_reason({"two_year_delinquent": {"is_two_year_plus": False, "oldest_year": 2025}}) == "county tax block"
    assert R.keep_reason({"tax_aging_surfaced": {"status": "delinquent"}}) == "county tax block"
    assert R.keep_reason({"guilford_tax_foreclosure": {"county": "Guilford"}}) == "county tax foreclosure record"
    assert R.keep_reason({"verification": [{"signal": "tax_lien", "verdict": "confirmed", "checked_at": "2026"}]}) \
        == "county check confirmed"


def test_a_balance_stands_unless_the_county_says_paid_or_never_owed():
    bal = {"tax_owed": {"balance": 500.0, "basis": "own_record"}}
    assert R.keep_reason(bal) == "tax balance on the row"
    for verdict in ("stale", "refuted"):
        assert R.keep_reason({**bal, "verification": [{"signal": "tax_lien", "verdict": verdict, "checked_at": "2026"}]}) is None
    assert R.keep_reason({**bal, "verification": [{"signal": "tax_lien", "verdict": "unconfirmed", "checked_at": "2026"}]}) \
        == "tax balance on the row"
