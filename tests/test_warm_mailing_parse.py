"""Bill-page address parsing in scripts/backfill_warm_tax_mailing.py."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "warm_mail", Path(__file__).resolve().parents[1] / "scripts" / "backfill_warm_tax_mailing.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def test_unit_line_above_the_street_is_kept():
    assert M.bill_mailing(["LEWIS HAZEL", "UNIT 5", "3568 DOGWOOD RD NE", "LELAND, NC 28451",
                           "View Appraisal Card"]) == "3568 DOGWOOD RD NE UNIT 5 LELAND, NC 28451"


def test_percent_care_of_inside_an_owner_line_is_kept():
    assert M.bill_mailing(["KENON, DAVID", "INA B HILL %DOUGLASS HILL", "159 GASTON ST",
                           "WARSAW, NC 28398"]) == "%DOUGLASS HILL, 159 GASTON ST WARSAW, NC 28398"


def test_second_owner_name_is_not_part_of_the_address():
    assert M.bill_mailing(["A SMITH", "B SMITH", "PO BOX 1", "KENLY, NC 27542"]) == "PO BOX 1 KENLY, NC 27542"


def test_street_without_zip_is_not_usable():
    assert M.clean("503 COUNTRY CLUB RD") is None
