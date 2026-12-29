"""Keep the payment rows a county source returns (DPA_LEAD_RULES: last payment date, amount and
payer; payment plan; every taxing unit).

Two destinations, never mixed:

  public_block()  what goes on the board and in the verification ledgers (both PUBLIC): dates,
                  amounts, years, taxing units, a plan status, and the payer only as a CATEGORY
                  against the owner (same / partial / different / not_published). No names.
  keep_private()  the full series WITH payer names, appended to
                  <PAYMENT_HISTORY_DIR or repo/data/payment_history>/<source>.jsonl (data/ is
                  git-ignored). Latest line per (source, county, parcel) wins.

scrub_payer_names() takes a raw dict that still carries payer names (any block, dict or list, any
depth), moves them to the private store and leaves the category. "not_published" means the source showed nothing to us; it is not
a finding that there is no plan or no payment.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

MAX_PUBLIC_SERIES = 12
NOT_PUBLISHED = "not_published"

#: A payment PLAN as a source words it. "Installment" alone is a bill's due schedule, not a plan.
_PLAN = re.compile(r"(?i)\b(?:payment|installment)\s+(?:plan|agreement|arrangement)\b"
                   r"|\bdeferred\s+payment\s+agreement\b")

#: keys that hold a payer's name, anywhere in a raw block
PAYER_NAME_KEYS = ("payer", "paid_by", "payer_name", "last_payment_payer", "PaidBy", "PayerName")
#: raw blocks known to have carried payer names (the scrub itself looks everywhere in raw)
PAYER_BLOCKS = ("avalon_wildfire", "avalon_wildfire_recovered", "rutherford_wildfire")

_RANK = {"same": 3, "partial": 2, "different": 1}


def private_dir() -> Optional[Path]:
    d = os.environ.get("PAYMENT_HISTORY_DIR")
    if d:
        return Path(d)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None                       # a test never writes into the checkout
    return Path(__file__).resolve().parents[2] / "data" / "payment_history"


def keep_private(source: str, county: Any, parcel: Any, rows: list[dict]) -> bool:
    """Append the full series (names included) to the private store. Never raises."""
    d = private_dir()
    if d is None or not rows:
        return False
    try:
        d.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"source": source, "county": county, "parcel": parcel,
                           "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "rows": rows}, default=str)
        path = d / (re.sub(r"[^A-Za-z0-9_.-]", "_", source) + ".jsonl")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        path.chmod(0o600)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _iso(v: Any) -> Optional[str]:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "").strip()
    if not s:
        return None
    for fmt, n in (("%Y-%m-%d", 10), ("%m/%d/%Y", 10), ("%m/%d/%y", 8), ("%m%d%Y", 8)):
        try:
            d = datetime.strptime(s[:n].strip(), fmt).date()
        except ValueError:
            continue
        return d.isoformat() if d.year >= 1900 else None
    return None


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return round(float(str(v).replace("$", "").replace(",", "")), 2)
    except ValueError:
        return None


def plan_status(texts: Iterable[Any]) -> str:
    """The source's own payment-plan wording when any status / flag text carries one."""
    for t in texts:
        m = _PLAN.search(str(t or ""))
        if m:
            return m.group(0).upper()
    return NOT_PUBLISHED


def payer_category(owner: Optional[str], payers: Iterable[Optional[str]]) -> str:
    """Best owner match among the payer names; 'not_published' when none can be compared."""
    best = None
    names = [p for p in payers if p]
    if owner and names:
        from .verification.verifiers.tax_lien_buncombe import owner_match
        for p in names:
            try:
                m = owner_match(owner, p)
            except Exception:  # noqa: BLE001
                m = None
            if m and (best is None or _RANK[m] > _RANK[best]):
                best = m
    return best or NOT_PUBLISHED


def public_block(rows: Iterable[dict], *, owner: Optional[str] = None, units: Optional[list] = None,
                 plan_texts: Iterable[Any] = ()) -> Optional[dict]:
    """The publishable view of a payment/bill series. Each input row may hold year, unit,
    paid_on, amount (the payment), billed, owed, status, paid_by (used only for the category).
    None when the source returned nothing to keep."""
    rows = [r for r in rows if isinstance(r, dict)]
    series, statuses, payments = [], [], []
    for r in rows:
        item: dict[str, Any] = {}
        if r.get("year") is not None:
            item["year"] = r["year"]
        if r.get("unit"):
            item["unit"] = str(r["unit"])[:60]
        paid_on = _iso(r.get("paid_on"))
        if paid_on:
            item["paid_on"] = paid_on
        for k in ("amount", "billed", "owed"):
            v = _num(r.get(k))
            if v is not None:
                item[k] = v
        status = str(r.get("status") or "").strip()
        if status:
            item["status"] = status[:40]
            statuses.append(status)
        if set(item) - {"year", "unit"}:
            series.append(item)
        if paid_on:
            payments.append((paid_on, _num(r.get("amount")), r.get("paid_by")))
    units = [u for u in (units or []) if u]
    if not series and not units:
        return None
    series.sort(key=lambda i: (i.get("paid_on") or "", str(i.get("year") or "")), reverse=True)
    last = max(payments, key=lambda p: p[0]) if payments else None
    out: dict[str, Any] = {
        "last_payment_date": last[0] if last else None,
        "last_payment_amount": last[1] if last else None,
        "payer_vs_owner": payer_category(owner, [last[2]]) if last else NOT_PUBLISHED,
        "payment_plan": plan_status([*plan_texts, *statuses]),
        "series": series[:MAX_PUBLIC_SERIES],
        "series_total": len(series),
    }
    if units:
        out["taxing_units"] = units
    return out


def unit_totals(line_items: Iterable[dict], year: Any = None) -> list[dict]:
    """[{unit, year, billed, owed}] from bill line items ({taxing_unit, amount, amount_due});
    one entry per unit."""
    agg: dict[str, list[float]] = {}
    for li in line_items:
        u = str((li or {}).get("taxing_unit") or "").strip()
        if not u:
            continue
        a = agg.setdefault(u, [0.0, 0.0])
        a[0] += _num(li.get("amount")) or 0.0
        a[1] += _num(li.get("amount_due")) or 0.0
    return [{"unit": u[:60], **({"year": year} if year is not None else {}),
             "billed": round(b, 2), "owed": round(o, 2)} for u, (b, o) in sorted(agg.items())]


def _names_in(v: Any) -> bool:
    if isinstance(v, dict):
        return any((k in PAYER_NAME_KEYS and x) or _names_in(x) for k, x in v.items())
    if isinstance(v, list):
        return any(_names_in(x) for x in v)
    return False


def _strip(v: Any, owner: Optional[str]) -> Any:
    """`v` with every payer-name key removed, at any depth of dicts and lists. The category is
    judged against the nearest `owner` above the name."""
    if isinstance(v, list):
        return [_strip(x, owner) for x in v]
    if not isinstance(v, dict):
        return v
    owner = v.get("owner") or owner
    out, names = {}, []
    for k, x in v.items():
        if k in PAYER_NAME_KEYS:
            if x:
                names.append(str(x))
        else:
            out[k] = _strip(x, owner)
    if names:
        key = "last_payment_payer_vs_owner" if "last_payment_payer" in v else "payer_vs_owner"
        out[key] = payer_category(owner, names)
    return out


def _collect(v: Any, source: str, county: Any, parcel: Any, out: dict) -> None:
    """The rows that are about to lose a payer name, as {(source, county, parcel): [row]}. One
    entry per parcel, because the latest private line per parcel wins."""
    if isinstance(v, list):
        for x in v:
            _collect(x, source, county, parcel, out)
        return
    if not isinstance(v, dict) or not _names_in(v):
        return
    county, parcel = v.get("county") or county, v.get("parcel") or parcel
    pays = v.get("payments") if isinstance(v.get("payments"), list) else []
    rows = []
    if _names_in(pays) or v.get("last_payment_payer"):
        rows = list(pays)                               # the whole series, named or not
        if v.get("last_payment_payer"):
            rows.append({"date": v.get("last_payment_date"),
                         "amount": v.get("last_payment_amount"),
                         "payer": v.get("last_payment_payer")})
    if any(v.get(k) for k in PAYER_NAME_KEYS if k != "last_payment_payer"):
        rows.append({k: x for k, x in v.items() if not isinstance(x, (dict, list))})
    if rows:
        out.setdefault((source, county, parcel), []).extend(rows)
    for k, x in v.items():
        if not (k == "payments" and rows):
            _collect(x, k if k in PAYER_BLOCKS else source, county, parcel, out)


def has_payer_names(raw: Any) -> bool:
    return isinstance(raw, dict) and _names_in(raw)


def scrub_payer_names(raw: dict, *, store: bool = True) -> dict:
    """`raw` with no payer names anywhere in it, list-shaped and nested blocks included (a copy
    when anything changed, else `raw` itself). The removed names go to the private store first."""
    if not has_payer_names(raw):
        return raw
    out = dict(raw)
    for k, v in raw.items():
        if k in PAYER_NAME_KEYS or not _names_in(v):
            continue
        if store:
            kept: dict = {}
            _collect(v, k, None, None, kept)
            for (source, county, parcel), rows in kept.items():
                keep_private(source, county, parcel, rows)
        out[k] = _strip(v, None)
    # a payer key sitting directly on raw, with no block around it
    loose = {k: raw[k] for k in PAYER_NAME_KEYS if k in raw}
    names = [str(x) for x in loose.values() if x]
    for k in loose:
        del out[k]
    if names:
        if store:
            keep_private("raw", None, None, [loose])
        out["payer_vs_owner"] = payer_category(raw.get("owner"), names)
    return out
