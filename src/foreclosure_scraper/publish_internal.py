"""What stays on the board but never goes into a published file (owner, 2026-12-27).

  drafts    stored letter / e-mail / text drafts. Removed from every published row and from any
            full rewrite; scripts/clear_outreach_drafts.py removes the stored ones.
  internal  heir_research, heir custody searches, payment history, the lane scores (until Y6), the
            minor/capacity/life-estate wording cautions and the split party list, suit defendant names, surplus facts and the refresh note. The board database keeps them;
            the files written from it do not carry them.

web_artifact.write_artifact and write_board_stream remove them from every file they publish. For a
file board (no database) write_artifact keeps a private copy (web_artifact.private_internal_path).
Nothing here mutates its argument.
"""
from __future__ import annotations

from typing import Any

#: whole raw blocks
INTERNAL_BLOCKS = frozenset({"heir_research", "payment_history", "pull_refresh", "court_payments",
                             "property_kind_evidence", "sc_county_sale",
                             "lane_scores", "heir_custody", "person_cautions",
                             "parties", "surplus", "value_fix", "vacant_per_county", "state_correction", "owner_record_suit"})
#: payment history carried inside another block (county tax blocks, verification evidence), any depth
PAYMENT_KEYS = frozenset({
    "payment_history", "payments", "paid_on", "last_payment_date", "last_payment_amount",
    "last_payment_payer_vs_owner", "payer_vs_owner", "late_payments", "late_payment_dates",
    "first_late_payment_on", "last_late_payment_on",
})
DRAFT_KEYS = ("letter", "sms", "email")


def _is_draft(key: str, value: Any) -> bool:
    if key != "email":
        return key in DRAFT_KEYS
    # an 'email' in an outreach block is the draft only when it is message text, not an address
    return isinstance(value, str) and value.startswith("Subject:")


def drop_drafts(v: Any, in_outreach: bool = False) -> Any:
    """`v` without message drafts in any outreach block at any depth (`v` itself if none)."""
    if isinstance(v, dict):
        out, changed = {}, False
        for k, x in v.items():
            if in_outreach and _is_draft(k, x):
                changed = True
                continue
            y = drop_drafts(x, in_outreach or "outreach" in str(k))
            changed = changed or y is not x
            out[k] = y
        return out if changed else v
    if isinstance(v, list):
        out_l = [drop_drafts(x, in_outreach) for x in v]
        return out_l if any(a is not b for a, b in zip(out_l, v)) else v
    return v


def _drop_payments(v: Any) -> Any:
    if isinstance(v, dict):
        out, changed = {}, False
        for k, x in v.items():
            if k in PAYMENT_KEYS:
                changed = True
                continue
            y = _drop_payments(x)
            changed = changed or y is not x
            out[k] = y
        return out if changed else v
    if isinstance(v, list):
        out_l = [_drop_payments(x) for x in v]
        return out_l if any(a is not b for a, b in zip(out_l, v)) else v
    return v


def scrub_raw(raw: dict, *, internal: bool) -> tuple[dict, dict]:
    """(publishable raw, {key: value the database must keep} for every block internal removal
    changed). Drafts are never in the second value."""
    raw = drop_drafts(raw)
    if not internal:
        return raw, {}
    out, kept, changed = {}, {}, False
    for k, v in raw.items():
        if k in INTERNAL_BLOCKS or k in PAYMENT_KEYS:
            kept[k] = v
            changed = True
            continue
        y = _drop_payments(v)
        if y is not v:
            kept[k] = v
            changed = True
        out[k] = y
    return (out if changed else raw), kept


def scrub_record(rec: dict, *, internal: bool) -> dict:
    """Scrub rec["raw"] on the record (the caller's own copy); returns the kept originals."""
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        return {}
    rec["raw"], kept = scrub_raw(raw, internal=internal)
    return kept
