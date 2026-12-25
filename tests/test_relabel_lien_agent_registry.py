"""scripts/relabel_lien_agent_registry.py: which lien-agent registry rows keep the tax lien type
(owner decision 2026-12-24: only rows carrying a real county tax record)."""
import importlib.util
import sys
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "scripts" / "relabel_lien_agent_registry.py"
_spec = importlib.util.spec_from_file_location("relabel_lien_agent_registry", _p)
R = importlib.util.module_from_spec(_spec); sys.modules["relabel_lien_agent_registry"] = R
_spec.loader.exec_module(R)
from foreclosure_scraper import cleanup_guard as G  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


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


# --- the full-run guard (cleanup_guard.reassert_cleanup) ------------------------------------

def _li(source="counties_generic.liensnc", lt=ListingType.TAX_LIEN, raw=None):
    return Listing(source=source, source_url="https://example.invalid/x", listing_type=lt, state="NC",
                   county="Wake", raw=raw or {})


def test_a_rescraped_registry_row_does_not_get_the_tax_type_back():
    li = _li(raw={"lien_agent_registry": {"was_type": "tax_lien"}})      # fresh type, prior note
    assert G.reassert_cleanup([li]) == {"registry_row_retyped": 1} and li.listing_type == ListingType.UNKNOWN
    new = _li()                                                           # a filing never seen before
    G.reassert_cleanup([new])
    assert new.listing_type == ListingType.UNKNOWN and new.raw["lien_agent_registry"]["was_type"] == "tax_lien"
    assert G.reassert_cleanup([li, new]) == {}                            # settled


def test_a_registry_row_with_a_county_tax_record_keeps_the_tax_type_both_ways():
    kept = _li(raw={"two_year_delinquent": {"years": [2023, 2024]}})
    assert G.reassert_cleanup([kept]) == {} and kept.listing_type == ListingType.TAX_LIEN
    flipped = _li(lt=ListingType.UNKNOWN, raw={"two_year_delinquent": {"years": [2023, 2024]}})   # producer's type
    G.reassert_cleanup([flipped])
    assert flipped.listing_type == ListingType.TAX_LIEN
    other = _li(source="counties_nc.wake_tax", lt=ListingType.UNKNOWN, raw={"two_year_delinquent": {"years": [2023]}})
    assert G.reassert_cleanup([other]) == {} and other.listing_type == ListingType.UNKNOWN   # not a registry row


def test_a_withdrawn_tax_claim_stays_withdrawn_when_the_producer_types_it_again():
    li = _li(source="counties_nc.nc_ptscloud_delinquent_tax",
             raw={"tax_claim_withdrawn": {"reason": "x", "listing_type": "tax_lien"}, "tax_label": {"was_type": "t"}})
    assert G.reassert_cleanup([li]) == {"withdrawn_tax_claim_retyped": 1}
    assert li.listing_type == ListingType.UNKNOWN and "tax_label" not in li.raw
    restored = _li(source="counties_nc.nc_ptscloud_delinquent_tax", raw={})      # --restore removed the note
    assert G.reassert_cleanup([restored]) == {} and restored.listing_type == ListingType.TAX_LIEN


def test_a_removed_unbacked_balance_does_not_come_back_but_a_county_balance_may():
    note = {"removed_balance": 812.5, "keys": ["tax_owed", "amount_owed", "tax_aging_high"]}
    li = _li(source="national.x", lt=ListingType.UNKNOWN,
             raw={"tax_owed_removed": dict(note), "tax_owed": {"balance": 812.5, "basis": "own_record"},
                  "tax_aging_high": {"x": 1}})
    assert G.reassert_cleanup([li]) == {"unbacked_balance_removed_again": 1}
    assert "tax_owed" not in li.raw and "tax_aging_high" not in li.raw and "tax_owed_removed" in li.raw
    real = _li(source="national.x", lt=ListingType.UNKNOWN,
               raw={"tax_owed_removed": dict(note), "tax_owed": {"balance": 812.5, "basis": "county_site_verified"}})
    other = _li(source="national.x", lt=ListingType.UNKNOWN,
                raw={"tax_owed_removed": dict(note), "tax_owed": {"balance": 300.0, "basis": "own_record"}})
    assert G.reassert_cleanup([real, other]) == {} and "tax_owed" in real.raw and "tax_owed" in other.raw


def test_the_guard_never_raises_and_can_be_switched_off(monkeypatch):
    assert G.reassert_cleanup([object(), {"raw": None}, {"raw": {"tax_claim_withdrawn": {}}, "listing_type": "tax_lien"}]) \
        == {"withdrawn_tax_claim_retyped": 1}
    monkeypatch.setenv("FULLRUN_CLEANUP_GUARD", "0")
    li = _li(raw={})
    assert G.reassert_cleanup([li]) == {"status": "disabled"} and li.listing_type == ListingType.TAX_LIEN


def test_the_notes_and_stamps_survive_the_merge_of_a_fresh_scrape_and_the_guard_restores_the_type():
    """merge_prior_board folds with fresh.merge(prior): fresh fields win, prior raw is backfilled."""
    notes = {"tax_claim_withdrawn": {"reason": "x"}, "tax_two_year_warm": {"approved": "2026-12-24"},
             "tax_two_year_excluded": {"reason": "extra_copy"}, "tax_owed_removed": {"removed_balance": 5.0},
             "tax_check_cleared": {"at": "2026-12-24"}, "check_cleared": {"comps": {}},
             "lien_agent_registry": {"was_type": "tax_lien"}}
    prior = _li(source="counties_nc.nc_ptscloud_delinquent_tax", lt=ListingType.UNKNOWN, raw=dict(notes))
    fresh = _li(source="counties_nc.nc_ptscloud_delinquent_tax", lt=ListingType.TAX_LIEN, raw={"scraped": 1})
    merged = fresh.merge(prior)
    assert set(notes) <= set(merged.raw)                       # every note and stamp is still there
    G.reassert_cleanup([merged])
    assert merged.listing_type == ListingType.UNKNOWN          # and the withdrawn claim stays withdrawn


def test_every_note_the_guard_and_the_scorer_read_is_kept_at_publish():
    from foreclosure_scraper.web_artifact import _slim_raw
    notes = {k: {"x": 1} for k in ("tax_claim_withdrawn", "lien_agent_registry", "tax_owed_removed",
                                   "tax_two_year_warm", "tax_two_year_excluded", "tax_check_cleared",
                                   "check_cleared", "estate_unverified")}
    assert set(notes) <= set(_slim_raw(dict(notes)))
