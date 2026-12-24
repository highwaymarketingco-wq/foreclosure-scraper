"""scripts/withdraw_unsupported_tax_claims.py: which rows lose their tax claim, and the note left."""
import importlib.util
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
_spec = importlib.util.spec_from_file_location(
    "withdraw_unsupported_tax_claims", REPO / "scripts" / "withdraw_unsupported_tax_claims.py")
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)


def _check(verdict, at="2026-10-08T00:00:00Z", signal="tax_lien"):
    return {"signal": signal, "verdict": verdict, "checked_at": at}


def test_bare_shell_is_withdrawn():
    assert w.decide_shell("tax_lien", None, {})[0] == "withdraw"
    assert w.decide_shell("tax_one_year_late", "", {"enrichment_reset": {"date": "2026-12-22"}})[0] == "withdraw"


def test_row_with_roll_record_or_parcel_is_not_a_shell():
    assert w.decide_shell("tax_lien", None, {w.ROLL_BLOCK: {"parcel": "725"}})[0] == "skip"
    assert w.decide_shell("tax_lien", "725", {})[0] == "skip"
    assert w.decide_shell("unknown", None, {})[0] == "skip"


def test_supported_rows_are_kept():
    assert w.decide_shell("tax_lien", None, {"tax_owed": {"balance": 500.8, "basis": "county_site_verified"}})[0] == "keep"
    assert w.decide_shell("tax_lien", None, {"verification": [_check("confirmed")]})[0] == "keep"
    assert w.decide_shell("tax_lien", None, {"tax_sale_status": "in_foreclosure"})[0] == "keep"
    assert w.decide_shell("tax_one_year_late", None, {"tax_aging_surfaced": {"tax_year": 2025}})[0] == "keep"


def test_paid_per_county_is_withdrawn_even_with_a_foreclosure_flag():
    raw = {"tax_sale_status": "in_foreclosure", "verification": [_check("stale", "2026-12-18T00:00:00Z")]}
    assert w.decide_shell("tax_lien", None, raw) == ("withdraw", "county site shows it paid")
    assert w.decide_shell("tax_lien", None, {"verification": [_check("refuted")]})[0] == "withdraw"


def test_newest_decisive_check_governs_and_unconfirmed_is_not_decisive():
    raw = {"verification": [_check("stale", "2026-10-08T00:00:00Z"), _check("confirmed", "2026-12-18T00:00:00Z"),
                            _check("unconfirmed", "2026-12-24T00:00:00Z"), _check("refuted", "2026-12-25T00:00:00Z", "comps")]}
    assert w.decide_shell("tax_lien", None, raw)[0] == "keep"
    assert w.decide_shell("tax_lien", None, {"verification": [_check("unconfirmed")]})[0] == "withdraw"


def test_registry_row_needs_the_removed_figure_note():
    assert w.decide_registry("tax_lien", {"tax_owed_removed": {"date": "2026-12-24"}})[0] == "withdraw"
    assert w.decide_registry("tax_lien", {})[0] == "keep"
    assert w.decide_registry("tax_lien", {"tax_owed_removed": {}, "tax_owed": {"balance": 9.0}})[0] == "keep"
    assert w.decide_registry("unknown", {"tax_owed_removed": {}})[0] == "skip"


def test_note_keeps_old_type_and_has_no_amount_keys():
    from foreclosure_scraper import enrichment_tax_owed as eto
    raw = {"tax_label": {"label": "tax_one_year_late", "was_type": "tax_lien"}}
    m = w.mark_block("tax_one_year_late", raw, "why", "X NC delinquent tax $1,487 owed (parcel 25258)", date(2026, 12, 24))
    assert m["listing_type"] == "tax_one_year_late" and m["label_was_type"] == "tax_lien"
    assert m["roll_parcel_in_description"] == "25258"
    assert not set(m) & set(eto._GENERIC_KEYS)


def test_signal_stack_loses_only_unscored_tax_signals():
    ss = {"count": 2, "signals": ["tax_lien", "recorded_debt"], "categories": ["FINANCIAL", "LIEN"]}
    out = w.signal_stack_without_tax(ss, {"signals": ["recorded_debt"]})
    assert out["signals"] == ["recorded_debt"] and "tax_lien" in ss["signals"]
    assert w.signal_stack_without_tax(ss, {"signals": ["tax_lien", "recorded_debt"]}) is None
    assert w.signal_stack_without_tax({"count": 1, "signals": ["tax_lien"], "categories": ["FINANCIAL"]}, {"signals": []}) == {
        "count": 0, "signals": [], "categories": []}
    assert w.signal_stack_without_tax(None, {}) is None


def test_checkable_row_is_kept_until_the_county_answers():
    raw = {"lrcpwa": {"reid": "12345"}}
    assert w.decide_shell("tax_lien", None, raw, "Madison")[0] == "keep"
    assert w.decide_shell("tax_lien", None, raw, "Guilford")[0] == "withdraw"       # no parcel-number lookup there
    assert w.decide_shell("tax_lien", None, raw, "Madison", "unconfirmed")[0] == "withdraw"
    assert w.decide_shell("tax_lien", None, raw, "Madison", "stale") == ("withdraw", "county site shows it paid")


def test_ledger_verdict_newer_than_the_row_stamps():
    assert w.decide_shell("tax_lien", None, {}, "Madison", "confirmed")[0] == "keep"
    old = {"verification": [_check("confirmed")]}
    assert w.decide_shell("tax_lien", None, old, "Madison", "stale")[0] == "withdraw"
    assert w.decide_shell("tax_lien", None, old, "Madison", "unconfirmed")[0] == "keep"


def _entry(verdict="confirmed", verifier="tax_lien_ptscloud", **ev):
    return {"latest": {"verdict": verdict, "verifier": verifier, "evidence": ev}}


def test_only_a_same_owner_answer_on_the_rows_own_roll_parcel_counts_as_county_confirmed():
    mark = {"roll_parcel_in_description": "55-501"}
    ok = dict(tax_parcel_from="withdrawn_roll_parcel", owner_match="same", tax_parcel="55501")
    assert w.county_confirmed_roll_parcel(_entry(**ok), mark)
    assert not w.county_confirmed_roll_parcel(_entry(**dict(ok, owner_match="partial")), mark)
    assert not w.county_confirmed_roll_parcel(_entry(**{k: v for k, v in ok.items() if k != "owner_match"}), mark)
    assert not w.county_confirmed_roll_parcel(_entry(**dict(ok, tax_parcel_from="lrcpwa_reid")), mark)
    assert not w.county_confirmed_roll_parcel(_entry("unconfirmed", **ok), mark)
    assert not w.county_confirmed_roll_parcel(_entry(verifier="avalon_tax", **ok), mark)
    assert not w.county_confirmed_roll_parcel(_entry(**dict(ok, tax_parcel="77777")), mark)   # another row's answer
    assert not w.county_confirmed_roll_parcel(_entry(**ok), None) and not w.county_confirmed_roll_parcel(None, mark)


def test_a_restored_row_is_kept_and_keeps_its_number_unless_the_county_says_paid():
    blk = w.restored_block({"roll_parcel_in_description": "55501"}, date(2026, 12, 24))
    assert blk["roll_parcel"] == "55501" and blk["at"] == "2026-12-24"
    assert not {"balance", "amount", "amount_owed", "total_due", "year"} & set(blk)   # nothing a tax reader takes
    assert w.decide_shell("tax_lien", None, {w.RESTORED: blk})[0] == "keep"
    assert w.decide_shell("tax_lien", None, {w.RESTORED: blk}, ledger_verdict="stale")[0] == "withdraw"
