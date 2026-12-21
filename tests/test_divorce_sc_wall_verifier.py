"""divorce_sc_wall verifier: a row carrying a REAL, already-confirmed divorce hit from
enrichment_sc_divorce.py (live FCCMS PublicPersonSearch, free/no-CAPTCHA) must never be
marked `wall` -- that premise was already invalidated and fixed for gap_matrix.py's sibling
"divorce" Spec on 2026-12-02 (scripts/gap_matrix.py's own comment: "FCCMS itself is not walled
at all -- enrichment_sc_divorce.py already queries it live, default-on, for all 46 SC
counties ... which is exactly why the sibling 'divorce' Spec's SC wall was removed outright").
This verifier was never updated to match, so it kept wall-labelling 19,817+ rows whose divorce
claim had already been independently verified by the very search that produced it.

The genuinely still-walled case (bulk NEW-lead discovery of divorce_notice listings straight
from SC Public Index, blocked by its own Client Challenge bot detector -- a different column,
"lt_divorce_notice", per that same gap_matrix.py comment) is untouched: `applies()` still
covers `listing_type == "divorce_notice"` rows.
"""
from __future__ import annotations

from foreclosure_scraper.verification.verifiers import divorce_sc_wall as dw


def _row(**raw_divorce):
    row = {"state": "SC"}
    if raw_divorce:
        row["raw"] = {"divorce": raw_divorce}
    return row


def test_confirmed_divorce_hit_is_not_walled():
    row = _row(case_count=1, cases=[{"case_number": "2026DR0001"}])
    assert dw.applies(row) is False


def test_divorce_notice_feed_row_still_walled():
    row = {"state": "SC", "listing_type": "divorce_notice"}
    assert dw.applies(row) is True


def test_sc_row_with_no_divorce_claim_not_walled():
    row = {"state": "SC"}
    assert dw.applies(row) is False


def test_non_sc_row_never_applies():
    row = {"state": "NC", "raw": {"divorce": {"case_count": 1}}}
    assert dw.applies(row) is False
