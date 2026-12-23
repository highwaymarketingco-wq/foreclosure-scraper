"""scripts/tax_label_sync.py --restore-needs-years: a watch-list label is taken off only when the
row's own record shows 2 or more completed unpaid years (PTS Cloud re-sync, 2026-12-23)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "tax_label_sync", Path(__file__).resolve().parents[1] / "scripts" / "tax_label_sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def test_a_label_comes_off_only_with_two_or_more_completed_years():
    assert not sync.restore_blocked("tax_one_year_late", "tax_lien", "tax_lien", "2_to_4_years")
    assert not sync.restore_blocked("tax_one_year_late", "tax_lien", "tax_lien", "5_plus_years")


def test_an_unknown_year_count_keeps_the_label_it_has():
    assert sync.restore_blocked("tax_one_year_late", "tax_lien", "tax_lien", "years_unknown")
    assert sync.restore_blocked("tax_bill_not_due", "tax_lien", "tax_lien", "years_unknown")


def test_rows_being_labelled_or_left_alone_are_not_affected():
    assert not sync.restore_blocked("tax_lien", "tax_one_year_late", "tax_lien", "one_year_late")
    assert not sync.restore_blocked("tax_lien", "tax_lien", "tax_lien", "years_unknown")
