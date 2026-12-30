"""A street ending is not a state (2026-12-30). Invented addresses."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_false_out_of_state as F  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.parcel_cache_join import apply_hit  # noqa: E402


def _row(mailing, ms, street="9 OTHER PL"):
    return {"state": "NC", "street_address": street, "raw": {
        "owner_mailing": {"mailing": mailing, "mail_state": ms, "out_of_state": True, "absentee": True},
        "signal_stack": {"count": 1, "signals": ["out_of_state_owner", "tax_lien"]},
        "skip_trace": {"out_of_state_owner": True},
        "red_flags": [{"type": "out_of_state_owner"}, {"type": "other"}]}}


def test_a_street_ending_stored_as_a_state_is_cleared_with_its_copies():
    for end in ("RD", "CT", "LN"):
        row = _row(f"12 ELSE {end}", end)
        patch, old = F.change(row)
        om = patch["owner_mailing"]
        assert "mail_state" not in om and om["out_of_state"] is False, end
        assert patch["signal_stack"]["signals"] == ["tax_lien"]
        assert patch["skip_trace"]["out_of_state_owner"] is False and patch["red_flags"] == [{"type": "other"}]
        assert old["owner_mailing"]["mail_state"] == end


def test_a_real_other_state_stays():
    assert F.change(_row("12 ELSE ST ATLANTA GA 30000", "GA")) == ({}, {})
    patch, _old = F.change(_row("12 ELSE ST ATLANTA GA 30000", "RD"))
    assert patch["owner_mailing"]["mail_state"] == "GA" and patch["owner_mailing"]["out_of_state"] is True
    assert "signal_stack" not in patch


def test_the_parcel_cache_join_no_longer_writes_one():
    li = Listing(source="counties_nc.test", source_url="https://x/y", state="NC", county="Testcounty",
                 listing_type="tax_lien", street_address="9 OTHER PL")
    apply_hit(li, {"owner_mailing": "12 ELSE RD"}, Counter())
    om = li.raw["owner_mailing"]
    assert om.get("mail_state") is None and not om.get("out_of_state")


def test_an_heir_row_loses_the_flag_but_keeps_its_tier():
    row = _row("12 ELSE RD", "RD")
    row["source"] = F.HEIR
    row["raw"]["distress_stack"] = {"tier": "WARM", "score": 40, "out_of_state": True}
    patch, _old = F.change(row)
    assert patch["distress_stack"] == {"tier": "WARM", "score": 40, "out_of_state": False}
