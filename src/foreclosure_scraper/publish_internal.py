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

import re
from typing import Any

#: whole raw blocks
INTERNAL_BLOCKS = frozenset({"heir_research", "payment_history", "pull_refresh", "court_payments",
                             "property_kind_evidence", "sc_county_sale",
                             "lane_scores", "heir_custody", "person_cautions",
                             "parties", "surplus", "value_fix", "vacant_per_county", "state_correction", "owner_record_suit"})
#: stamps, withheld candidates and working notes the board database keeps and no published file
#: carries (decided 2026-12-29; several hold names, mailing addresses or phone numbers)
BOARD_ONLY = frozenset({
    "rutherford_roll", "duplicate_of",
    "lien_stack_screened", "rod_candidates", "gis_attrs", "gapfill", "probate_screen",
    "assessor_card_check", "enrichment_reset", "columbus_record_type_landed", "parcel_id_original",
    "geocode_source", "webtaxpay_screen", "probate_index_reps", "rekeyed", "polk_tax_screen",
    "owner_mailing_candidates", "_mecklenburg_mydt_checked", "merged_container", "contact_candidates",
    "personal_property_on_site", "bill_address_line", "street_address_cleared_reason",
    "parcel_from_exact_address", "gis_candidates", "obituary_match", "broadcast_reset",
    "tenure_candidates", "columbus_map_account_crosswalk", "last_sale_candidates",
    "storm_damage_candidates", "divorce_date_rescore", "cama_candidates", "owner_conflict_candidates",
    "avalon_wildfire_recovered", "skip_trace_candidates", "owner_phone_candidates",
    "parcel_from_point", "owner_mailing_removed", "owner_of_record_unresolved", "phone_search",
})
INTERNAL_BLOCKS = INTERNAL_BLOCKS | BOARD_ONLY
#: decided 2026-12-30: notes of what a repair removed or tried (several keep the removed value: a
#: name, an address, another row's balance). Never published. They stay in web_artifact.RAW_KEEP,
#: so a full rewrite of the board keeps them: the pipeline reads several back.
INTERNAL_BLOCKS = INTERNAL_BLOCKS | frozenset({
    "landed_enrich", "location_fill", "resolver_conflict_undone", "name_check",
    "tax_claim_withdrawn", "tax_owed_removed", "junk_removed", "mailing_repair",
    # holds the call gate reads back (call_ready.py); the second names an owner
    "call_duplicate_of", "tax_bill_other_owner",
})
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


#: a social security number as a roll or a notice writes it inside an owner's name. A bare
#: nine-digit run is left alone: on names it is usually an account or permit number.
_SSN = re.compile(r"(?<!\d)\d{3}([- ])\d{2}\1\d{4}(?!\d)|(?<=SSN)[ :#]*\d{9}(?!\d)", re.I)
#: keys whose text names a person; a parcel number of the same shape sits under other keys
_NAME_KEY = re.compile(r"owner|defendant|plaintiff|grantor|grantee|decedent|taxpayer|name", re.I)
_NOT_NAME_KEY = re.compile(r"parcel|(^|_)(id|ids|pin)$|number|account|url", re.I)
SSN_MASK = "***-**-****"


def mask_names(v: Any, named: bool = False) -> Any:
    """`v` with SSN-shaped text masked in every string under a name-like key (`v` if none)."""
    if isinstance(v, str):
        return _SSN.sub(SSN_MASK, v) if named and _SSN.search(v) else v
    if isinstance(v, dict):
        out = {k: mask_names(x, not _NOT_NAME_KEY.search(str(k))
                             and (named or bool(_NAME_KEY.search(str(k))))) for k, x in v.items()}
        return out if any(out[k] is not v[k] for k in v) else v
    if isinstance(v, list):
        out_l = [mask_names(x, named) for x in v]
        return out_l if any(a is not b for a, b in zip(out_l, v)) else v
    return v


def scrub_record(rec: dict, *, internal: bool) -> dict:
    """Scrub rec["raw"] on the record (the caller's own copy); returns the kept originals.
    A published record (internal) also has its name fields masked (mask_names)."""
    if internal:
        for k, v in mask_names(rec).items():
            if k != "raw":
                rec[k] = v
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        return {}
    rec["raw"], kept = scrub_raw(raw, internal=internal)
    if internal:
        rec["raw"] = mask_names(rec["raw"])
    return kept
