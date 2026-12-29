"""One dated foreclosure stage per row, what kind of suit a lis pendens row is, and which sales
need a follow-up (docs/DPA_LEAD_RULES.md 1.0 item 4, section 2A, rules 19/26/27/32 and 28/85).

Pure: reads one stored row (dict), no I/O. Everything comes from facts already on the row. A
stage is never guessed: where nothing on the row says what a suit is, it is "unclassified" with a
reason, and a passed sale date is "outcome unknown", never "sold". A judgment is not a sale. Three limits on what counts:
  - a tax_lien ledger verdict of paid / not owed takes the pre-foreclosure label off, and an SC tax
    sale whose bill was paid before the sale date leaves the follow-up queue;
  - raw.tax_sale_status = in_foreclosure counts only when the row's own county block says so;
  - an aggregator listing gets a stage only from a sale date, court record or county check.

raw.foreclosure_stage = {stage, date, date_kind, kind, suit_kind?, pre_foreclosure, label?,
                         may_be_withdrawn?, reason?, last_checked, as_of}
raw.sale_followup     = {status: sale_near | passed_check_status, sale_date, why,
                         reported_pulled?, as_of}
Day counts are not stored (they go stale); a reader counts from sale_date.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from .enrichment_corroboration import _classify_slug
from .signal_freshness import to_date
from .verification.core import bill_not_late, read_record

PRE_LABEL = "pre-foreclosure: headed to foreclosure"
SALE_NEAR_DAYS = 14
NC_UPSET_DAYS = 10

FORECLOSURE_KINDS = frozenset({"mortgage", "tax", "hoa", "foreclosure_unspecified"})
#: stages at which a filed foreclosure has no sale date yet
PRE_STAGES = frozenset({"suit_filed", "judgment_entered", "referred_to_master", "notice_recorded",
                        "county_foreclosure_flag"})
SALE_TYPES = frozenset({"foreclosure_sale", "sheriff_sale", "hoa_sale"})

_HOA = re.compile(r"owners['’]?\s*assoc|owners['’]?\s+of\b|homeowners|property owners|condominium|"
                  r"horizontal property|\bH\.?O\.?A\b", re.I)
_TAX_TEXT = re.compile(r"tax foreclosure|foreclosure of (a )?tax|tax lien|ad valorem|delinquent tax|"
                       r"G\.?S\.?\s*105-37[45]", re.I)
_MTG_TEXT = re.compile(r"mortgage foreclosure|foreclosure of (a |the )?(real estate )?mortgage|"
                       r"deed of trust|substitute trustee|mortgage of real (estate|property)|"
                       r"foreclosure of real estate mortgage", re.I)
_FC_TEXT = re.compile(r"foreclosure|foreclose", re.I)
_SALE_NOTICE = re.compile(r"notice of sale|master[- ]in[- ]equity('s)? (notice of )?sale|"
                          r"court sale notice|foreclosure sale|notice of foreclosure", re.I)
_PARTITION = re.compile(r"\bpartition", re.I)
_QUIET = re.compile(r"quiet(ing)? (the )?title|clear title|determine (the )?heirs|adverse possession", re.I)
_LENDER = re.compile(r"\bbank\b|mortgage|loan|credit union|financ|servic|funding|savings|"
                     r"trust company|lending", re.I)
_CITY = re.compile(r"^\s*(the )?(city|town|village) of\b", re.I)
_CODE = re.compile(r"code enforcement|cod(e)? compliance|local cod|inspections", re.I)
_UTILITY = re.compile(r"public service company|enbridge|power|electric|department of transportation|"
                      r"pipeline|gas\b", re.I)
_ENDED_JUDGMENT = re.compile(r"cancel|satisf|dismiss|vacat|withdr|expire|releas|terminat", re.I)
_ENDED_COURT = frozenset({"vacated", "settled", "ended", "disposed - finalized", "dismissed"})


def _d(v) -> Optional[date]:
    return to_date(v)


def _block(raw: dict, key: str) -> dict:
    v = raw.get(key)
    return v if isinstance(v, dict) else {}


def _verdicts(raw: dict) -> list:
    v = raw.get("verification")
    return [read_record(e) for e in v if isinstance(e, dict)] if isinstance(v, list) else []


def _verdict(raw: dict, signal: str, verdict: str, reason: str | None = None) -> bool:
    for e in _verdicts(raw):
        if e.get("signal") == signal and e.get("verdict") == verdict:
            if reason is None or (e.get("evidence") or {}).get("reason") == reason:
                return True
    return False


def tax_ledger_paid(raw: dict) -> bool:
    """The county tax check says the bill was paid (stale) or never owed (refuted). A 'stale'
    answer that only says the open bill is not late yet is neither."""
    return any(e.get("signal") == "tax_lien" and e.get("verdict") in ("stale", "refuted")
               and not bill_not_late(e)
               for e in _verdicts(raw))


def _ledger_paid_timing(raw: dict, sale: date) -> Optional[str]:
    """'before' | 'after' | 'unknown' for a ledger-paid row against its sale date; None when the
    ledger does not say paid. Only a payment date on the levy year the sale sells (the year
    before it) proves 'before'; a bill dropped from a list proves no date."""
    if not tax_ledger_paid(raw):
        return None
    for e in _verdicts(raw):
        if e.get("signal") != "tax_lien" or e.get("verdict") not in ("stale", "refuted") or bill_not_late(e):
            continue
        ev = e.get("evidence") if isinstance(e.get("evidence"), dict) else {}
        if ev.get("sold_at_tax_sale_years") or ev.get("sold_at_tax_sale_on"):
            return "unknown"
        for b in ev.get("bills_checked") or []:
            if isinstance(b, dict) and b.get("year") == sale.year - 1 and _d(b.get("paid_on")):
                return "before" if _d(b["paid_on"]) < sale else "after"
    return "unknown"


def _squash(v) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())


#: county blocks that can carry the county's own in-foreclosure flag:
#: (raw key, the block's county field, the scraper that writes it, what says "in foreclosure")
_FLAG_BLOCKS = (
    ("nc_its_public_tax", "county", "nc_its_public_tax",
     lambda b: b.get("status") == "in_tax_foreclosure"),
    ("nc_ptscloud_delinquent_tax", "tenant", "nc_ptscloud_delinquent_tax",
     lambda b: bool(_block(b, "flags").get("in_foreclosure"))),
    ("guilford_tax_foreclosure", "county", "guilford_tax_foreclosures",
     lambda b: b.get("signal") == "tax_foreclosure_pipeline"),
)


def county_flag(row: dict) -> Optional[bool]:
    """None: the row has no in-foreclosure flag. True: a block for the row's own county says so
    (on another source's row, for the same parcel). False: unsupported; it counts for nothing."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    if raw.get("tax_sale_status") != "in_foreclosure":
        return None
    for key, county_field, writer, says in _FLAG_BLOCKS:
        b = _block(raw, key)
        if not b or not says(b) or _squash(b.get(county_field)) != _squash(row.get("county")):
            continue
        if str(row.get("source") or "").endswith(writer):
            return True
        pid = _squash(row.get("parcel_id"))
        if pid and pid in {_squash(b.get(k)) for k in ("parcel", "parcel_raw", "parcel_id", "pin", "reid")}:
            return True
    return False


def is_aggregator(row: dict) -> bool:
    return _classify_slug(str(row.get("source") or "")) == "aggregator"


def aggregator_evidence(row: dict, today: date) -> bool:
    """What an aggregator row needs before it gets a stage. Its case_number is a listing id and
    its wording is marketing, so neither counts."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    return bool(
        _sale_date(row) or _upset_deadline(row, raw, today) or county_flag(row)
        or raw.get("court_sale_status") or _block(raw, "court")
        or any(_verdict(raw, sig, "confirmed") for sig in
               ("foreclosure_sale_list", "foreclosure_rod", "nc_ecourts_case"))
        or _verdict(raw, "foreclosure_sale_list", "stale", "removed_before_sale"))


def _text(row: dict, raw: dict) -> str:
    n = _block(raw, "public_notice")
    return " ".join(str(x) for x in (row.get("description"), n.get("text"), n.get("preview_text")) if x)


def _foreclosure_of(plaintiff: str, text: str) -> str:
    if _HOA.search(plaintiff) or (not plaintiff and _HOA.search(text[:400])):
        return "hoa"
    if _TAX_TEXT.search(text) or re.search(r"county of\b|\bcounty$|tax collector", plaintiff, re.I):
        return "tax"
    if _MTG_TEXT.search(text) or _LENDER.search(plaintiff):
        return "mortgage"
    return "foreclosure_unspecified"


def classify_suit(row: dict) -> tuple[str, str]:
    """(suit_kind, basis) for a lis pendens row. suit_kind in FORECLOSURE_KINDS is a foreclosure;
    every other value is a court paper that is not headed to a sale, or 'unclassified'."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    source = str(row.get("source") or "")
    plaintiff = str(row.get("plaintiff") or "").strip()
    if plaintiff.lower() == "none":
        plaintiff = ""
    text = _text(row, raw)
    ec = _block(raw, "nc_ecourts")
    if ec.get("signal") in ("lien_claim", "judgment_lien"):
        return "lien_or_judgment", "NC judgment search signal"
    sub = str(_block(raw, "court").get("subtype") or "").lower()
    if not sub:
        m = re.search(r"Common Pleas (foreclosure) case", text, re.I)
        sub = "foreclosure" if m else ""
    if "foreclosure" in sub:
        return _foreclosure_of(plaintiff, ""), "court case subtype"
    if "judg" in sub:
        return "debt_judgment", "court case subtype"
    for mark, kind in (("partition", "partition"), ("possession", "possession"),
                       ("real prop", "real_property_other"), ("condemn", "condemnation"),
                       ("debt", "debt_suit")):
        if mark in sub:
            return kind, "court case subtype"
    if row.get("foreclosure_process") == "tax":
        return "tax", "source states a tax foreclosure"
    desc = str(row.get("description") or "")
    if re.match(r"\s*CV - Condemnation\b", desc) or re.search(r"Road/Route", text[:600]):
        return "utility_or_condemnation", "notice text"
    if re.search(r"claim and delivery|\(collection", text[:600], re.I):
        return "debt_suit", "notice text"
    if re.search(r"of real estate mortgage", plaintiff, re.I):
        return "mortgage", "notice caption"
    if "bankruptcy court" in plaintiff.lower():
        return "bankruptcy_notice", "plaintiff"
    if _UTILITY.search(plaintiff) and not _LENDER.search(plaintiff):
        return "utility_or_condemnation", "plaintiff"
    if _CODE.search(plaintiff):
        return "code_enforcement", "plaintiff"
    if _CITY.search(plaintiff) and not _FC_TEXT.search(text):
        return "municipal_suit", "plaintiff"
    if _PARTITION.search(text):
        return "partition", "notice text"
    if _QUIET.search(text):
        return "quiet_title", "notice text"
    if _TAX_TEXT.search(text):
        return "tax", "notice text"
    if _MTG_TEXT.search(text) or _FC_TEXT.search(text):
        return _foreclosure_of(plaintiff, text), "notice text"
    if source.endswith(("greenville_mie_adverts", "charleston_mie")):
        return _foreclosure_of(plaintiff, text) if plaintiff else "foreclosure_unspecified", \
            "master-in-equity sale list"
    if source.endswith("nod_discovery"):
        return "mortgage", "recorded notice of default / trustee filing"
    if re.match(r"\s*(N/FCL|FCL)\b", str(row.get("description") or "")):
        return "foreclosure_unspecified", "register of deeds foreclosure notice"
    if _SALE_NOTICE.search(text) and (row.get("case_number") or re.search(r"\bby virtue of\b", text[:600], re.I)):
        return _foreclosure_of(plaintiff, text), "sale notice"
    if re.match(r"\s*S/TR\b", str(row.get("description") or "")) or source.endswith("substitute_trustee"):
        return "trustee_substitution_only", "a new trustee was recorded; no suit or notice on the row"
    if source.endswith("national.distressed"):
        return "not_a_court_suit", "listing text, no case"
    if re.match(r"\s*LIS/?P\b", str(row.get("description") or "")):
        return "unclassified", "recorded lis pendens; the index does not say what the suit is"
    if _LENDER.search(plaintiff):
        return "unclassified", "a lender filed it; the row does not say it is a foreclosure"
    return "unclassified", "nothing on the row says what the suit is"


def _court_ended(raw: dict) -> Optional[str]:
    ec = _block(raw, "nc_ecourts")
    for k in ("civilJudgmentStatus", "judgmentType"):
        if _ENDED_JUDGMENT.search(str(ec.get(k) or "")):
            return f"court record says {ec.get(k)}"
    if _verdict(raw, "nc_ecourts_case", "stale", "judgment_no_longer_in_force"):
        return "court check: judgment no longer in force"
    st = str(_block(raw, "court").get("status") or "").lower()
    if st in _ENDED_COURT:
        return f"court status {st}"
    return None


def _filed(row: dict, raw: dict) -> tuple[Optional[date], Optional[str]]:
    for value, kind in ((_block(raw, "court").get("filed_date"), "filed"),
                        (raw.get("filing_date"), "filed"),
                        (_block(raw, "nc_ecourts").get("ordered_date_iso"), "recorded")):
        d = _d(value)
        if d:
            return d, kind
    m = re.search(r"\b(?:filed|recorded) (\d{4}-\d{2}-\d{2})", str(row.get("description") or ""))
    if m and _d(m.group(1)):
        return _d(m.group(1)), "filed" if "filed" in m.group(0) else "recorded"
    n = _block(raw, "public_notice")
    for k in ("published_date", "published_at", "publication_date"):
        d = _d(n.get(k))
        if d:
            return d, "notice_published"
    return None, None


def _last_checked(row: dict, raw: dict) -> Optional[str]:
    seen = [str(e.get("checked_at") or "")[:10] for e in _verdicts(raw)
            if str(e.get("signal") or "") in ("foreclosure_sale_list", "foreclosure_rod", "nc_ecourts_case")]
    seen.append(str(row.get("last_seen") or "")[:10])
    seen = [s for s in seen if _d(s)]
    return max(seen) if seen else None


def estimated_sale_date(raw: dict, sale) -> bool:
    """True when the row's sale_date is only our own estimate from a recorded notice (older
    nod_discovery rows wrote recorded date + 90 days into sale_date). Not a sale date."""
    est = _d(_block(raw, "nod").get("estimated_sale_date"))
    return est is not None and est == _d(sale)


def _sale_date(row: dict) -> Optional[date]:
    """The row's sale or auction date; a filing date is not one (distress_score._sale_date_of)."""
    from .distress_score import _sale_date_of
    from .models import Listing
    if not row.get("sale_date") and not _block(row.get("raw") or {}, "greenville_mie").get("sale_date"):
        return None
    if estimated_sale_date(row.get("raw") or {}, row.get("sale_date")):
        return None
    li = Listing.model_construct(**{k: row.get(k) for k in ("source", "listing_type", "raw")},
                                 sale_date=row.get("sale_date"))
    return _sale_date_of(li, row.get("raw") or {})


def _upset_deadline(row: dict, raw: dict, today: date) -> Optional[date]:
    ub = _block(raw, "upset_bid")
    for v in (row.get("upset_bid_deadline"), ub.get("deadline_iso") if ub.get("in_window") else None):
        d = _d(v)
        if d and d >= today:
            return d
    return None


def stage_of(row: dict, today: date) -> Optional[dict]:
    """The raw.foreclosure_stage block, or None when nothing puts the row at or on the way to a
    sale and it is not a lis pendens row (a delinquent-roll row gets none)."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    lt = str(row.get("listing_type") or "")
    state = str(row.get("state") or "").upper()
    if raw.get("not_a_lead_reason") and lt != "lis_pendens":
        return None
    sale = _sale_date(row)
    sc = _block(raw, "sc_tax_stage").get("stage") if state == "SC" else None
    upset = _upset_deadline(row, raw, today)
    flag = county_flag(row)
    out: dict = {"stage": None, "date": None, "date_kind": None, "kind": None,
                 "pre_foreclosure": False}

    def put(stage, d=None, date_kind=None):
        out.update(stage=stage, date=d.isoformat() if d else None,
                   date_kind=date_kind if d else None)

    def by_sale_date():
        if sale >= today:
            put("sale_dated", sale, "sale")
        elif state == "NC" and (today - sale).days <= NC_UPSET_DAYS:
            put("sale_date_passed_upset_window_possible", sale, "sale")
        else:
            put("sale_date_passed_outcome_unknown", sale, "sale")

    if lt == "lis_pendens":
        kind, basis = classify_suit(row)
        out["suit_kind"], out["suit_basis"] = kind, basis
        if kind not in FORECLOSURE_KINDS:
            d, dk = _filed(row, raw)
            out.update(date=d.isoformat() if d else None, date_kind=dk if d else None,
                       reason="suit not classified" if kind == "unclassified"
                       else "not a foreclosure suit")
            return _finish(out, row, raw, today)
        out["kind"] = kind
    elif lt == "tax_sale_overage":
        out["kind"] = "tax"
        d = _d(_block(raw, "tax_sale_overage").get("tax_sale_date")) or sale
        put("surplus_after_sale", d, "sale")
        return _finish(out, row, raw, today)
    elif lt in SALE_TYPES:
        out["kind"] = "hoa" if lt == "hoa_sale" else (
            "tax" if row.get("foreclosure_process") == "tax" else
            _foreclosure_of(str(row.get("plaintiff") or ""), _text(row, raw)))
    elif lt == "tax_sale":
        out["kind"] = "tax"
    elif flag:
        out["kind"] = "tax"
    elif raw.get("court_sale_status") or upset:
        out["kind"] = "foreclosure_unspecified"
    elif not (state == "SC" and sc in ("sold_in_redemption", "flc_held", "sale_scheduled",
                                        "on_sale_list_result_unknown")):
        return None
    else:
        out["kind"] = "tax"

    ended = _court_ended(raw) if lt == "lis_pendens" else None
    css = raw.get("court_sale_status")
    redeem = _d(_block(raw, "sc_tax_stage").get("redemption_deadline"))
    if ended:
        d, dk = _filed(row, raw)
        put("ended", d, dk)
        out["reason"] = ended
    elif _verdict(raw, "foreclosure_sale_list", "stale", "removed_before_sale"):
        put("removed_from_sale_list", sale, "sale")
    elif upset:
        put("upset_bid_open", upset, "upset_deadline")
    elif sc == "sold_in_redemption":
        put("sold_redemption_open", redeem, "redemption_deadline")
    elif sc == "flc_held":
        put("held_by_forfeited_land_commission", redeem, "redemption_deadline")
    elif sc == "past_redemption_unknown_sale_result":
        put("sale_outcome_unknown", sale, "sale")
    elif css == "sold_unconfirmed":
        put("sold_not_yet_final", sale, "sale")
    elif sale:
        by_sale_date()
    elif css == "sale_noticed" or lt in SALE_TYPES:
        put("sale_noticed_date_not_published")
    elif lt == "tax_sale":
        if state == "SC" and sc in ("not_due", "penalty", "in_execution"):
            return None                      # a standing roll row: no sale on record
        return None
    elif flag and out["kind"] == "tax":
        put("county_foreclosure_flag")
    else:
        d, dk = _filed(row, raw)
        status = str(_block(raw, "court").get("status") or row.get("auction_status") or "").lower()
        text = _text(row, raw)
        desc = str(row.get("description") or "")
        source = str(row.get("source") or "")
        if status == "judgment":
            put("judgment_entered", d, dk)
        elif status.startswith("referred to master"):
            put("referred_to_master", d, dk)
        elif source.endswith(("greenville_mie_adverts", "charleston_mie")) or (
                _SALE_NOTICE.search(text[:300]) and "summons" not in text[:600].lower()):
            put("sale_noticed_date_not_published", d, dk)
        elif source.endswith(("nod_discovery", "cchs_us4_rod", "rod_logan", "rod_captcha",
                              "foreclosure_starts")) or re.match(r"\s*(N/FCL|FCL|NOD)\b", desc):
            put("notice_recorded", d, dk)
        else:
            put("suit_filed", d, dk)

    pulled = (str(row.get("auction_status") or "") == "presumed_withdrawn"
              or bool(_block(raw, "pulled_sale").get("presumed_withdrawn")))
    if pulled and out["stage"] not in ("ended", "removed_from_sale_list"):
        out["may_be_withdrawn"] = True
    if out["stage"] and is_aggregator(row) and not aggregator_evidence(row, today):
        out.update(stage=None, date=None, date_kind=None,
                   reason="aggregator listing only: no sale date, court record or county check")
        out.pop("may_be_withdrawn", None)
    paid = tax_ledger_paid(raw)
    if paid and out["kind"] == "tax":
        out["ledger_says_paid"] = True
    if out["stage"] in PRE_STAGES and out["kind"] in FORECLOSURE_KINDS and not sale and not paid:
        out["pre_foreclosure"] = True
        out["label"] = PRE_LABEL
    return _finish(out, row, raw, today)


def _finish(out: dict, row: dict, raw: dict, today: date) -> dict:
    if out.get("stage") and not out.get("date") and "reason" not in out:
        out["reason"] = "no date published on the row"
    out["last_checked"] = _last_checked(row, raw)
    out["as_of"] = today.isoformat()
    return out


def followup_of(row: dict, today: date, stage: Optional[dict] = None) -> Optional[dict]:
    """raw.sale_followup: a sale within 14 days, or a passed sale date whose outcome is not on
    the row. Read from the row's own sale date, not from what still scores."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    lt = str(row.get("listing_type") or "")
    sale = _sale_date(row)
    if sale is None or lt == "tax_sale_overage" or (sale - today).days > SALE_NEAR_DAYS:
        return None
    pulled = _verdict(raw, "foreclosure_sale_list", "stale", "removed_before_sale")
    out = {"sale_date": sale.isoformat(), "as_of": today.isoformat()}
    if pulled:
        out["reported_pulled"] = True
    state = str(row.get("state") or "").upper()
    kind = (stage or {}).get("kind")
    paid = _ledger_paid_timing(raw, sale) if state == "SC" and kind in ("tax", None) else None
    if paid == "before" and sale < today:
        return None                      # paid before the sale: nothing to follow up
    if paid:
        out["ledger_says_paid"] = True
    if sale >= today:
        out["status"] = "sale_near"
        out["why"] = ("county or firm list no longer carries it: confirm" if pulled
                      else f"sale within {SALE_NEAR_DAYS} days")
        return out
    out["status"] = "passed_check_status"
    if paid == "after":
        out["why"] = "tax paid after the sale date: confirm redeemed or never sold"
    elif paid:
        out["why"] = "county check shows nothing owed, payment date unknown: confirm paid before the sale or sold"
    elif pulled:
        out["why"] = "removed from the sale list before the date: confirm paid, postponed or cancelled"
    elif state == "NC" and today - sale <= timedelta(days=NC_UPSET_DAYS):
        out["why"] = "upset-bid window may be open"
    elif state == "SC" and kind == "tax" and today - sale <= timedelta(days=366):
        out["why"] = "sale result not on the row: if sold, redemption is still open"
    else:
        out["why"] = "outcome unknown: sold, postponed, pulled or surplus"
    return out


def paid_before_sale_dropped(row: dict, today: date, stage: Optional[dict] = None) -> bool:
    """True when followup_of dropped this row only because its bill was paid before the sale."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    sale = _sale_date(row) if tax_ledger_paid(raw) else None
    return (sale is not None and sale < today and str(row.get("state") or "").upper() == "SC"
            and str(row.get("listing_type") or "") != "tax_sale_overage"
            and (stage or {}).get("kind") in ("tax", None)
            and _ledger_paid_timing(raw, sale) == "before")
