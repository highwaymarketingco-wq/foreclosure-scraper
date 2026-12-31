"""Mailing state/ZIP fill and county phone promotion (HOT audit faults, 2026-12-31)."""
import importlib.util
from pathlib import Path

from foreclosure_scraper.enrichment_county_phone import promote_county_alternate, shared_numbers

_spec = importlib.util.spec_from_file_location(
    "fix_mail", Path(__file__).resolve().parent.parent / "scripts" / "fix_mail_phone_stamp.py")
fm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fm)

REF = [["10 Oak Road", "", "Forest Park", "NC", "28000-1234"],
       ["5 Elm St", None, "Aville", "NC", "28001"], ["5 Elm St", None, "Btown", "NC", "28002"],
       ["PO BOX 7", None, "Aville", "NC", "28001"], ["PO BOX 7", None, "Aville", "NC", "28009"]]


def test_fill_only_on_one_county_answer():
    ix = fm.build_index(REF)
    assert fm.fill_mail("10 OAK RD FOREST PARK", ix)[:2] == ("10 OAK RD FOREST PARK NC 28000", "NC")
    assert fm.fill_mail("10 OAK RD", ix)[0] == "10 OAK RD FOREST PARK NC 28000"
    assert fm.fill_mail("5 ELM ST", ix)[0] == ""
    assert fm.fill_mail("P O BOX 7 AVILLE", ix)[0] == ""
    assert fm.fill_mail("99 NOWHERE LN", ix)[0] == ""


def test_needs_mail():
    row = lambda s, st="NC": {"state": st, "raw": {"owner_mailing": {"mailing": s}}}
    assert fm.needs_mail(row("10 OAK RD")) == "10 OAK RD"
    assert not fm.needs_mail(row("10 OAK RD AVILLE NC 28001"))
    assert not fm.needs_mail(row("UNKNOWN"))
    assert not fm.needs_mail(row("10 OAK RD", "SC"))


def _raw(county_owner="DOE JANE HEIRS", **alt):
    a = {"phone": "(828) 555-0102", "county_published": True, "county_owner": county_owner,
         "source": "buncombe_accela", "match": "parcel_id", **alt}
    return {"owner_phone": {"phone": "(828) 555-0101", "source": "ncsbe_voter", "do_not_dial": True,
                            "do_not_dial_reason": "x", "alternates": [a]}}


def test_promote():
    raw = _raw()
    got = promote_county_alternate(raw, "Jane Doe Heirs")
    assert got["phone"].endswith("0102") and raw["owner_phone"]["alternates"][0]["do_not_dial"]
    assert promote_county_alternate(raw, "Jane Doe Heirs") is None          # idempotent
    assert promote_county_alternate(_raw("ROE JOHN"), "Jane Doe Heirs") is None
    assert promote_county_alternate(_raw(confidence="unconfirmed"), "Jane Doe Heirs") is None
    assert promote_county_alternate(_raw(), "Jane Doe Heirs", {"8285550102"}) is None


def test_shared_numbers():
    assert shared_numbers([("828-555-0102", "AA BB"), ("8285550102", "CC DD"),
                           ("8285550103", "AA BB"), ("8285550103", "BB AA")]) == {"8285550102"}


def test_street_suffix_is_not_a_state():
    from foreclosure_scraper.call_ready import mailing_sane
    assert not mailing_sane("10 OAK RD") and not mailing_sane("12 PINE CT")
    assert mailing_sane("10 OAK RD AVILLE NC") and mailing_sane("10 OAK RD AVILLE NC 28001")


def test_bad_state_zip_never_filled():
    ix = fm.build_index([["1 A ST", "Aville", "NC", "10022"], ["2 B ST", "Aville", "XX", "28001"]])
    assert not ix["full"]


def test_block_with_its_own_address_is_left():
    assert fm.block_disagrees({"source": "lincoln_county_gis", "mailing": "1 A ST"}, "Cleveland")
    assert fm.block_disagrees({"street": "9 Z RD", "mailing": "1 A ST"}, "Gaston")
    assert not fm.block_disagrees({"source": "parcel_cache", "mailing": "1 A ST"}, "Gaston")


def test_office_number_in_the_county_table_is_shared():
    from foreclosure_scraper.enrichment_county_phone import table_shared
    t = {"buncombe_accela": {"8285550102": [frozenset({"DOE"}), frozenset({"ACME", "BUILDERS"})],
                             "8285550103": [frozenset({"DOE", "JANE"}), frozenset({"DOE", "JOHN"})]}}
    assert table_shared(t) == {"8285550102"}
    assert promote_county_alternate(_raw(), "Jane Doe Heirs", table_shared(t), t) is None
    assert promote_county_alternate(_raw(), "Jane Roe Heirs", (), t) is None   # not listed for this owner


def test_spelled_home_states():
    from foreclosure_scraper.call_ready import has_state
    assert has_state("PO BOX 1 LOCKHART S C") and has_state("1 A ST AVILLE SOUTH CAROLINA 29000")
    assert not has_state("12 NORTH CAROLINA AVE")
