"""An aged-out decisive answer followed by an unconfirmed try is paced like any other retry.

The decisive answer stays in `latest` (it outranks the unconfirmed one), so `latest.checked_at`
never moves; is_due() used to answer "due, ttl" every round and the sweep asked for the same
rows hundreds of times (Mac, 2026-12-24).
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from foreclosure_scraper.verification import ledger as L

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def _verifier(**kw):
    base = dict(name="v", version=1, ttl_days=7.0, retry_days=7.0, transient_retry_days=0.25,
                is_transient=lambda rec: (rec.get("evidence") or {}).get("reason") == "down")
    base.update(kw)
    return SimpleNamespace(**base)


def _entry(latest_age, attempt=None):
    e = {"latest": {"verdict": "confirmed", "checked_at": _iso(latest_age),
                    "verifier": "v", "verifier_version": 1}}
    if attempt is not None:
        e["last_attempt"] = attempt
    return e


def test_aged_out_answer_with_no_later_try_is_due():
    assert L.is_due(_entry(20), _verifier(), NOW) == (True, "ttl")
    same = {"verdict": "confirmed", "checked_at": _iso(20)}
    assert L.is_due(_entry(20, same), _verifier(), NOW) == (True, "ttl")


def test_recent_unconfirmed_try_holds_the_row_back():
    e = _entry(20, {"verdict": "unconfirmed", "checked_at": _iso(0.02)})
    assert L.is_due(e, _verifier(), NOW) == (False, "retry")


def test_the_retry_comes_due_again_after_retry_days():
    e = _entry(20, {"verdict": "unconfirmed", "checked_at": _iso(8)})
    assert L.is_due(e, _verifier(), NOW) == (True, "retry")


def test_a_source_health_reason_uses_the_short_retry():
    young = _entry(20, {"verdict": "unconfirmed", "checked_at": _iso(0.1), "reason": "down"})
    old = _entry(20, {"verdict": "unconfirmed", "checked_at": _iso(0.5), "reason": "down"})
    assert L.is_due(young, _verifier(), NOW) == (False, "retry_transient")
    assert L.is_due(old, _verifier(), NOW) == (True, "retry_transient")


def test_answer_still_inside_its_ttl_is_not_due():
    e = _entry(2, {"verdict": "unconfirmed", "checked_at": _iso(0.02)})
    assert L.is_due(e, _verifier(), NOW) == (False, "ttl")


def test_record_keeps_the_reason_of_an_unconfirmed_try():
    led = L.Ledger("jail_booking")
    row = {"state": "NC", "county": "Wake", "parcel_id": "123", "street_address": "1 A St"}
    ok = L.VerificationResult(signal="jail_booking", verdict="confirmed", verifier="v",
                              verifier_version=1, checked_at=_iso(20), evidence={})
    bad = L.VerificationResult(signal="jail_booking", verdict="unconfirmed", verifier="v",
                               verifier_version=1, checked_at=_iso(0.01),
                               evidence={"reason": "down"})
    led.record(row, ok, now=NOW - timedelta(days=20))
    e = led.record(row, bad, now=NOW)
    assert e["last_attempt"]["reason"] == "down"
