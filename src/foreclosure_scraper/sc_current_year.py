"""South Carolina: a bill that is not late yet is never a delinquent year. Pure: no I/O.

A levy-year Y bill is late from January 16 of Y+1 (tax_calendar, S.C. Code 12-45-70 and 12-45-180).
Some county portals mark the CURRENT bill "Sold at Tax Sale", and tax_lien_qpaybill (to v5) listed
that bill as a delinquent year and added its amount. SC is read by stage, not by year count
(docs/DPA_LEAD_RULES.md 1.0), so the SOLD fact stays (reason, sold_at_tax_sale_years and _on);
only the year lists and amounts lose the bill that was not late on the day it was read.

"Late" is judged on the day the county was read (a record's checked_at), so a stored answer does
not change its meaning when January comes: only a new check can say the bill went unpaid.

Read side (verification.core.records_of, verification.apply.attachable), stored balances
(tax_binding.restore_verified_tax, enrichment_tax_owed.tax_year_status) and the repair script
(scripts/repair_sc_current_year.py) all use this module. North Carolina is not touched.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from .tax_calendar import levy_year, levy_year_is_delinquent

#: the verifiers that only read South Carolina county sites
SC_VERIFIERS = frozenset({
    "tax_lien_qpaybill", "tax_lien_paystar", "tax_lien_paystar_search", "tax_lien_billtrax",
    "tax_lien_greenville", "tax_lien_florence", "tax_lien_corebtpay", "tax_lien_pickens",
    "tax_lien_york",
})
#: the reason of an answer that rested on the not-late bill alone and records no sale
ONLY_CURRENT = "only_current_bill"


def as_of(value: Any, today: Optional[date] = None) -> date:
    """The day a stored answer was read (its ISO checked_at), else today."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return today or date.today()


def is_late(year: Any, on: date) -> Optional[bool]:
    """True / False for an SC levy year on `on`; None for a value that is no year."""
    y = levy_year(year)
    return None if y is None else levy_year_is_delinquent(y, "SC", None, on)


def split_years(years: Any, on: date) -> tuple[list, list]:
    """(kept, not late yet) of a year list, order and value types kept. A value that is no year
    stays in the kept list."""
    kept, early = [], []
    for y in years or []:
        (early if is_late(y, on) is False else kept).append(y)
    return kept, early


def _clean_amounts(block: dict, on: date) -> Optional[dict]:
    """A copy of an evidence block whose delinquent_by_year loses the not-late years (their
    amounts go to not_yet_delinquent_due); None when there is nothing to drop."""
    dby = block.get("delinquent_by_year")
    if not isinstance(dby, dict):
        return None
    early = {y: a for y, a in dby.items() if is_late(y, on) is False}
    if not early:
        return None
    out = dict(block)
    out["delinquent_by_year"] = {y: a for y, a in dby.items() if y not in early}
    pending = dict(out.get("not_yet_delinquent_due") or {})
    for y, a in early.items():
        pending[y] = round(float(pending.get(y) or 0) + float(a or 0), 2)
    out["not_yet_delinquent_due"] = pending
    return out


def clean_record(rec: Any, today: Optional[date] = None) -> Any:
    """The tax_lien record without the bills that were not late on the day it was read; the SAME
    object when nothing has to change. A record left with nothing late is no longer `confirmed`:
    it is `unconfirmed`, reason sold_at_tax_sale when the county marked a sale (so the claim keeps
    scoring and the sale stays on the row), else only_current_bill."""
    if not isinstance(rec, dict) or rec.get("signal") != "tax_lien" \
            or rec.get("verifier") not in SC_VERIFIERS:
        return rec
    ev = rec.get("evidence")
    if not isinstance(ev, dict):
        return rec
    on = as_of(rec.get("checked_at"), today)
    new_ev = _clean_amounts(ev, on)
    searched = ev.get("searched")
    new_searched = None
    if isinstance(searched, list):
        cleaned = [(_clean_amounts(s, on) if isinstance(s, dict) else None) for s in searched]
        if any(c is not None for c in cleaned):
            new_searched = [s if c is None else c for s, c in zip(searched, cleaned)]
    related = ev.get("related_account")
    new_related = _clean_amounts(related, on) if isinstance(related, dict) else None
    if new_ev is None and new_searched is None and new_related is None:
        return rec
    out = dict(rec)
    e = new_ev if new_ev is not None else dict(ev)
    if new_searched is not None:
        e["searched"] = new_searched
    if new_related is not None:
        e["related_account"] = new_related
    if new_ev is not None:
        late = e["delinquent_by_year"]
        total = round(sum(float(a or 0) for a in late.values()), 2)
        e.update(total_delinquent=total, years_delinquent=len(late))
        if late:
            if "under_500" in e:
                e["under_500"] = total < 500
            if "de_minimis" in e:
                e["de_minimis"] = total < 25.0
        else:
            e.pop("under_500", None)
            e.pop("de_minimis", None)
            if rec.get("verdict") == "confirmed":
                sold = e.get("reason") == "sold_at_tax_sale" or e.get("sold_at_tax_sale_years") \
                    or e.get("sold_at_tax_sale_on")
                e["reason"] = "sold_at_tax_sale" if sold else ONLY_CURRENT
                out["verdict"] = "unconfirmed"
    out["evidence"] = e
    return out


def clean_stored_owed(to: Any, today: Optional[date] = None) -> tuple[str, Optional[dict]]:
    """raw['tax_owed'] written from an SC county check (basis county_site_verified):
    ("same", None) nothing to change; ("gone", None) it held only not-late bills, so it goes;
    ("years", copy) some of its years were not late (the balance needs the check's own amounts:
    the copy's balance is unchanged). Any other tax_owed is "same"."""
    if not isinstance(to, dict) or to.get("basis") != "county_site_verified" \
            or to.get("verifier") not in SC_VERIFIERS:
        return "same", None
    on = as_of(to.get("checked_at"), today)
    kept, early = split_years(to.get("delinquent_years"), on)
    if not early:
        return "same", None
    if not kept:
        return "gone", None
    pending = sorted({*(to.get("not_yet_late_years") or []), *early})
    out = dict(to, delinquent_years=kept, years_delinquent=len(kept), not_yet_late_years=pending,
               unpaid_bill_years=len(kept) + len(pending))
    out["year"] = sorted(kept)[0]
    return "years", out


def drop_stored_owed(raw: dict) -> None:
    """Take out a county-check balance that held only not-late bills, and what was made from it.
    A source's own blocks (two_year_delinquent, the roll) are left alone."""
    raw.pop("tax_owed", None)
    surf = raw.get("tax_aging_surfaced")
    if isinstance(surf, dict) and surf.get("source") == "county_site_verified":
        for k in ("tax_aging_surfaced", "tax_aging_high", "tax_big_old"):
            raw.pop(k, None)
    ao = raw.get("amount_owed")
    if isinstance(ao, dict) and ao.get("source") == "tax_owed":
        raw.pop("amount_owed", None)
    raw.pop("tax_county_check", None)
