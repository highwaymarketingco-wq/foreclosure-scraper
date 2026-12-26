"""A row whose owner survives only in owner_name (the 2026-12-22 cleanup blanked the
duplicate `defendant`) must still have an owner, or jail and prison matches get cleared."""
from foreclosure_scraper.enrichment_incarceration import _owner_of
from foreclosure_scraper.models import Listing
from foreclosure_scraper.verification.verifiers import jail_booking as v


def _li(**kw):
    return Listing(source="test", source_url="http://x", state="NC", county="Henderson County", **kw)


def test_owner_name_is_used_when_nothing_else_names_the_owner():
    assert _owner_of(_li(owner_name="DOE JOHN A")) == "DOE JOHN A"


def test_mailing_owner_and_defendant_still_win():
    assert _owner_of(_li(owner_name="C", defendant="B", raw={"owner_mailing": {"owner": "A"}})) == "A"
    assert _owner_of(_li(owner_name="C", defendant="B")) == "B"


def test_verifier_view_of_a_board_row_carries_owner_name():
    li = v.as_listing({"state": "NC", "county": "Henderson", "owner_name": "DOE JOHN A"})
    assert _owner_of(li) == "DOE JOHN A"
