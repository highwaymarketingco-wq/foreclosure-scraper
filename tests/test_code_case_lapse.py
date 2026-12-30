"""A closed code case stays out of the score after the answer expires (R18, 2026-12-30)."""
from datetime import date

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 30)


def _li(source, raw):
    return Listing.model_validate({"source": source, "source_url": "https://example.invalid/1",
                                   "state": "NC", "county": "Gaston", "listing_type": "unknown",
                                   "last_seen": "2026-12-01T00:00:00", "raw": raw})


def _gastonia(ids_read, ids_now):
    return {"distressed": True,
            "code_enforcement": {"source": "gastonia_cityview_locator", "has_open": True,
                                 "violations": [{"case_id": i, "status": "Open"} for i in ids_now]},
            "verification": [{"signal": "code_enforcement", "verifier": "code_enforcement_gastonia",
                              "verdict": "stale", "checked_at": "2026-12-04T00:00:00Z",
                              "expires_at": "2026-12-18T00:00:00Z",
                              "evidence": {"reason": "case_closed", "claimed_case_ids": ids_read}}]}


def _names(li):
    return {s[0] for s in D._collect(li, None, TODAY).signals}


def test_an_expired_closed_answer_still_ends_the_case():
    li = _li(D._GASTONIA_CASE_SOURCE, _gastonia(["C1", "C2"], ["C1", "C2"]))
    assert not _names(li) & {"code_enforcement", "distressed_condition"}


def test_a_newer_case_brings_the_signal_back():
    li = _li(D._GASTONIA_CASE_SOURCE, _gastonia(["C1"], ["C1", "C9"]))
    assert "code_enforcement" in _names(li)


def test_the_condemned_answer_stops_once_the_feed_reads_the_row_again():
    rec = {"signal": "code_enforcement", "verifier": "code_enforcement_spartanburg", "verdict": "stale",
           "checked_at": "2026-12-25T00:00:00Z", "expires_at": "2027-01-24T00:00:00Z", "evidence": {}}
    raw = {"code_enforcement": True, "condemned": True, "distressed": True, "verification": [rec]}
    assert "code_enforcement" not in _names(_li(D._SPARTANBURG_CONDEMNED_SOURCE, raw))
    again = _li(D._SPARTANBURG_CONDEMNED_SOURCE, raw)
    again.last_seen = again.last_seen.replace(day=28)
    assert "code_enforcement" in _names(again)
