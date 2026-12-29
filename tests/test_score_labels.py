"""R18 closed Charlotte case is not scored; R41 / R43 label-only patches. Made-up rows."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import apply_score_labels as A  # noqa: E402

from foreclosure_scraper import distress_score as D  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

TODAY = date(2026, 12, 29)


def _li(verdict="stale", reason="case_closed", checked="2026-12-25T00:00:00Z", **raw):
    rec = {"signal": "code_enforcement", "verifier": "code_enforcement_charlotte", "verdict": verdict,
           "checked_at": checked, "expires_at": "2027-01-08T00:00:00Z", "evidence": {"reason": reason},
           "governs": []}
    block = {"has_open": True, "source": "charlotte_open_data", "open_violations": 1}
    return Listing(source="city_websites.charlotte_open_data", source_url="https://example.test/1",
                   listing_type="distressed", state="NC", county="Mecklenburg", parcel_id="12345678",
                   raw={"code_enforcement": block, "distressed": True, "verification": [rec], **raw})


def _signals(li):
    return {x[0] for x in D._collect(li, None, TODAY).signals}


def test_open_case_scores_and_closed_case_does_not():
    assert {"code_enforcement", "distressed", "distressed_condition"} <= _signals(_li("confirmed", ""))
    assert not _signals(_li()) & {"code_enforcement", "distressed", "distressed_condition"}


def test_closed_stays_closed_after_the_verdict_expires():
    li = _li(checked="2026-01-01T00:00:00Z")
    li.raw["verification"][0]["expires_at"] = "2026-01-15T00:00:00Z"
    assert "distressed" not in _signals(li)


def test_condemned_row_is_not_touched():
    assert "distressed" in _signals(_li(condemned=True))


def test_rehab_figure_with_no_basis_is_labelled_assumed_and_unchanged():
    rec = {"source": "x", "source_url": "https://example.test/2", "listing_type": "distressed", "state": "NC",
           "county": "", "raw": {"distress_stack": {"tier": "WARM"},
                                 "calc": {"rehab_expected": 5000.0, "rehab_tier": "gut"}}}
    upd, old, what = A.changes(rec, TODAY, {"r41", "r43"}, False)
    assert upd["calc"] == {"rehab_expected": 5000.0, "rehab_tier": "gut", "rehab_basis": "assumed:earlier-run"}
    assert old["calc"] == rec["raw"]["calc"] and "county_unknown" in upd and len(what) == 2
