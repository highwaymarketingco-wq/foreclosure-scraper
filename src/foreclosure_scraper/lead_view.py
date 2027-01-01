"""The short lead view (rule 84, setting 23): what a person reads to drop a row in about 15
seconds, then the first-call facts on one screen (playbook Part 3).

Pure: takes one board row dict and its private lead record. Every line is a value with its source
and date, or "unknown" with the reason. It changes nothing and scores nothing.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from . import lead_records
from .call_ready import UNMET_WORDS, death_fact, estate_fact, record, sale_fact, tax_fact
from .tax_binding import VERIFIED_SOURCE, verified_checks_row

WEIGHTS_NOTE = ("Tier and score use this board's own weights. The course gives none "
                "(DPA_LEAD_RULES.md 6.2 rule 7). A score only shortlists; a person grades.")
UNKNOWN = "unknown"
#: tax_fact statuses whose years and total are about this row's parcel. Everything else
#: (unconfirmed, wall, other parcel, older checker with a wrong-parcel defect) shows no verifier figure.
_OWN_PARCEL_STATUSES = frozenset({"confirmed", "tax_check_old", "tax_under_two_years", "tax_no_late_years",
                                  "tax_balance_de_minimis",
                                  "tax_amount_unknown", "tax_years_unknown", "tax_paid", "tax_not_owed", "tax_bill_not_due", "sold_at_tax_sale"})
#: decided on the verdict alone, before tax_fact looks at which parcel was checked
_UNBOUND_STATUSES = frozenset({"tax_paid", "tax_not_owed", "tax_bill_not_due", "sold_at_tax_sale"})


def _raw(row: dict) -> dict:
    r = row.get("raw")
    return r if isinstance(r, dict) else {}


def _line(label: str, value: str, source: Optional[str] = None, on: Optional[str] = None) -> dict:
    return {"label": label, "value": value, "source": source, "date": on}


def _value_line(row: dict) -> dict:
    calc = _raw(row).get("calc") or {}
    v = calc.get("as_is_value")
    if not v:
        return _line("Value as it sits", "unknown: no county value or comparable sales on the row")
    basis = calc.get("as_is_source") or "basis not stored"
    return _line("Value as it sits", f"${v:,.0f} ({basis}; not checked by a person)", basis)


def _owed(t: dict) -> str:
    total = t.get("total")
    return "amount unknown" if total is None else f"${total:,.2f}"


def _years(t: dict) -> str:
    n = t.get("years")
    return "years unknown" if n is None else str(n)


def _tax_line(row: dict, today: date) -> dict:
    label = "Tax years unpaid"
    t = tax_fact(row, today)
    status = t["status"]
    why = UNMET_WORDS.get(status) or t.get("reason") or status
    if status == "tax_record_foreign":          # the list figure is that other parcel's too
        return _line(label, f"unknown: {why}")
    own = status in _OWN_PARCEL_STATUSES
    if own and status in _UNBOUND_STATUSES:
        ev = (record(_raw(row), "tax_lien") or {}).get("evidence")
        if not verified_checks_row(row, ev if isinstance(ev, dict) else {}):
            own, why = False, f"{status}, but the check is not tied to this row's parcel"
    if own and t.get("checked_on"):
        src, on = t.get("source"), t.get("checked_on")
        if status in ("tax_paid", "tax_not_owed", "tax_bill_not_due"):
            return _line(label, f"none: {why}", src, on)
        if status != "sold_at_tax_sale":
            return _line(label, f"{_years(t)} ({_owed(t)}); check: {status}", src, on)
        if t.get("years"):
            return _line(label, f"{t['years']} ({_owed(t)}); sold at a tax sale", src, on)
        why = "the county check shows a tax sale and states no years"
    owed = _raw(row).get("tax_owed") or {}
    n = owed.get("years_delinquent")
    # a figure an earlier check wrote is not a list figure
    if n is not None and VERIFIED_SOURCE not in (owed.get("basis"), owed.get("source")):
        return _line(label, f"{n} (from the list; not confirmed still unpaid: {why})", owed.get("source"))
    return _line(label, f"unknown: {why}")


def _owner_status_line(row: dict) -> dict:
    d = death_fact(row)
    if d["record"]:
        tie = {True: "tied to this parcel", False: "NOT tied to this parcel"}.get(d["tied"], "tie unproven")
        return _line("Owner status", f"death on record, {tie}; not proven without two sources",
                     ", ".join(d["record"]), d.get("date_of_death"))
    if d["weak"]:
        return _line("Owner status", "death hint only; unproven", ", ".join(d["weak"]), d.get("date_of_death"))
    return _line("Owner status", "unknown: nothing on file says alive or dead")


def _occupancy_line(row: dict, rec: dict) -> dict:
    if rec["occupancy"] != UNKNOWN:
        return _line("Occupancy", rec["occupancy"], rec["occupancy_how"], rec["occupancy_on"])
    vac = _raw(row).get("vacancy")
    hint = " (software vacancy hint on the row, unverified)" if vac else ""
    return _line("Occupancy", "unknown: nobody has checked" + hint)


def _owner_count_line(row: dict) -> dict:
    heirs = _raw(row).get("heir_candidates")
    if isinstance(heirs, list) and heirs:
        return _line("Owners / heirs", f"{len(heirs)} heir candidates, not verified", "heir_candidates")
    return _line("Owners / heirs", "unknown: no heir list; the roll name is not a count")


def quick_view(row: dict, rec: dict, today: date) -> list[dict]:
    """The five dismiss facts of setting 23, plus the clock and the person's grade."""
    out = [_value_line(row), _tax_line(row, today), _owner_status_line(row),
           _occupancy_line(row, rec), _owner_count_line(row)]
    sale = sale_fact(row, today)
    if sale and sale.get("sale_on"):
        out.append(_line("Sale", f"{sale['sale_on']} ({sale.get('window')})", sale.get("kind"),
                         sale.get("last_seen")))
    if rec["grade"]:
        out.append(_line("Grade", f"{rec['grade']}: {rec['grade_reason']}", rec["graded_by"], rec["graded_on"]))
    else:
        out.append(_line("Grade", "none: a prospect until a person grades it"))
    return out


def first_call_facts(row: dict, rec: dict, today: date) -> list[dict]:
    """The playbook's 14 call facts. What the board cannot know reads "ask on the call"."""
    ask = "unknown: ask on the call"
    heirs = _raw(row).get("heir_candidates") if isinstance(_raw(row).get("heir_candidates"), list) else []
    relations = sorted({str(h.get("relation")) for h in heirs if isinstance(h, dict) and h.get("relation")})
    death = death_fact(row)
    estate = estate_fact(row, today)
    where = ", ".join(str(row.get(k)) for k in ("street_address", "city", "county", "state") if row.get(k))
    names = ", ".join(dict.fromkeys(str(n) for n in death["_names"] if n))
    probate = rec["probate_status"]
    if probate == UNKNOWN and estate.get("open") in ("open", "unknown"):
        probate = f"notice or case on file (open: {estate['open']}), seen {estate.get('seen_on') or 'date not stored'}"
    contacts = len(rec["contact_log"])
    facts = [
        ("Relationship to the deceased", ", ".join(relations) or ask),
        ("Deceased owner's name", names or ask),
        ("Property", where or "unknown: no address on the row"),
        ("Tax delinquency", _tax_line(row, today)["value"]),
        ("Deceased status of each owner", _owner_status_line(row)["value"]),
        ("Heir list", f"{len(heirs)} candidates on file" if heirs else ask),
        ("Probate status", probate),
        ("Family cooperation", ask),
        ("Occupancy", _occupancy_line(row, rec)["value"]),
        ("Who uses it / collects rent", ask),
        ("What the owner wants", ask),
        ("Can the family cure it themselves", ask),
        ("Willing to sell", rec["willing_to_sell"]),
        ("Number of co-heirs", _owner_count_line(row)["value"]),
    ]
    out = [_line(label, value) for label, value in facts]
    out.append(_line("Contact attempts logged", str(contacts)))
    out.append(_line("Revisit on", rec["revisit_on"] or "not set"))
    return out


_PHONE_BLOCKS = ("owner_phone", "skip_trace", "free_phones", "contact_candidates", "notice_contact")


def _row_numbers(value: Any, name: str = "") -> set[str]:
    if isinstance(value, dict):
        return set().union(*[_row_numbers(v, str(k)) for k, v in value.items()], set())
    if isinstance(value, list):
        return set().union(*[_row_numbers(v, name) for v in value], set())
    if any(w in name for w in ("phone", "number", "alternate")) and not any(w in name for w in ("parcel", "case")):
        n = lead_records.number_key(value)
        return {n} if n else set()
    return set()


def do_not_contact_flags(row: dict, rec: dict, suppressed: Optional[dict] = None) -> list[str]:
    """What must not be contacted on this lead: everyone marked on its own record, plus any
    do-not-contact name or number on file anywhere that appears on the row."""
    flags = [f"person {p} (marked on this lead)" for p in rec["do_not_contact"]]
    if not suppressed:
        return flags
    raw = _raw(row)
    heirs = raw.get("heir_candidates") if isinstance(raw.get("heir_candidates"), list) else []
    names = [row.get("owner_name"), row.get("defendant"), *death_fact(row)["_names"],
             *(h.get("name") for h in heirs if isinstance(h, dict)),
             *(c["person"] for c in rec["contact_log"])]
    for p in sorted(suppressed["persons"]):
        if p not in rec["do_not_contact"] and any(lead_records.name_matches(p, n) for n in names if n):
            flags.append(f"person {p} (name match; treat as the same person until checked)")
    on_row = set().union(*[_row_numbers(raw.get(k), k) for k in _PHONE_BLOCKS], set())
    flags += [f"number ending {n[-4:]} is on this row; do not dial or text it"
              for n in sorted(on_row & suppressed["numbers"])]
    return flags


def render(row: dict, rec: dict, today: date, *, layup: Optional[str] = None,
           suppressed: Optional[dict] = None, record_note: Optional[str] = None) -> str:
    raw = _raw(row)
    tier = (raw.get("distress_stack") or {}).get("tier") or "no tier"
    head = f"{row.get('county')}, {row.get('state')} | parcel {row.get('parcel_id') or 'unknown'} | {tier}"
    banner = [f"*** DO NOT CONTACT: {x} ***" for x in do_not_contact_flags(row, rec, suppressed)]
    if record_note:
        banner.append(f"Private record not shown: {record_note}")
    lines = [*banner, head, f"Owner on the list: {row.get('owner_name') or 'unknown'}",
             f"Row source: {row.get('source') or 'none on row'} | {row.get('source_url') or 'no source link'}"
             f" | first seen {str(row.get('first_seen') or 'unknown')[:10]}"]
    if layup:
        lines.append("Quiet-title layup: " + layup)
    lines.append("\n15-second view")
    for f in quick_view(row, rec, today):
        tail = "; ".join(x for x in (f["source"], f["date"]) if x)
        lines.append(f"  {f['label']}: {f['value']}" + (f"  [{tail}]" if tail else ""))
    lines.append("\nFirst-call facts")
    lines += [f"  {f['label']}: {f['value']}" for f in first_call_facts(row, rec, today)]
    lines.append("\n" + WEIGHTS_NOTE)
    return "\n".join(lines)
