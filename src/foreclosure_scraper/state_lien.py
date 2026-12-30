"""State agency liens (SC DEW, SC Department of Revenue) are not county property tax.

A registry row can also be merged with a county delinquent-tax roll; the county's balance and tax
signal then stay as they are (county_tax_present).
"""
from __future__ import annotations

from typing import Optional

SOURCES = (
    "counties_sc.sc_dew_lien_registry",
    "counties_sc.sc_dor_tax_lien",
    "counties_sc.sc_state_tax_lien",
    "counties_sc.sc_dor_delinquent_taxpayers",
)
#: in a source slug or raw block name: a county tax office's record
_COUNTY_MARKS = ("qpaybill", "paystar", "billtrax", "ptscloud", "delinquent", "tax_sale",
                 "tax_distress", "unpaid_tax", "tax_roll", "tax_bill")


def is_state_lien_source(source: Optional[str]) -> bool:
    return str(source or "") in SOURCES


def county_tax_present(raw: Optional[dict], source: Optional[str] = None) -> bool:
    """A county tax block, or a county tax source merged into the row."""
    raw = raw if isinstance(raw, dict) else {}
    names = [str(e.get("source") or "") for e in (raw.get("also_seen_in") or []) if isinstance(e, dict)]
    for key, block in raw.items():
        if not isinstance(block, dict) or key == "tax_owed":
            continue
        # two_year_delinquent is derived: only the source it names says whose it is
        names.append(str(block.get("source") or "") if key == "two_year_delinquent" else key)
    return any(mark in n for n in names if n != str(source or "") and n not in SOURCES
               and not n.startswith("sc_dor") for mark in _COUNTY_MARKS)


_BALANCE_FIELDS = ("total_due", "balance_owed", "total_delinquent", "balance")
_FIRST_BLOCKS = ("multi_year_delinquent_tax", "qpaybill_roll")     # the aggregate first
_BLOCK_SOURCE = {"qpaybill_roll": "counties_sc.qpaybill_delinquent_roll"}


def _county_name(name: str) -> bool:
    return (name not in SOURCES and not name.startswith("sc_dor") and not name.endswith("sc_dor_tax_lien")
            and any(m in name for m in _COUNTY_MARKS))


def county_balance(raw: Optional[dict]) -> Optional[tuple[float, str]]:
    """(balance, county source slug) from a county tax block on the row; None when no block
    states an amount (a merged source name alone says nothing about how much)."""
    raw = raw if isinstance(raw, dict) else {}
    rest = sorted(k for k in raw if k not in _FIRST_BLOCKS and _county_name(k)
                  and k not in ("two_year_delinquent", "tax_owed"))
    for key in (*_FIRST_BLOCKS, *rest):
        block = raw.get(key)
        if not isinstance(block, dict):
            continue
        for field in _BALANCE_FIELDS:
            try:
                amount = float(block.get(field) or 0)
            except (TypeError, ValueError):
                continue
            if amount > 0:
                return amount, str(block.get("source") or _BLOCK_SOURCE.get(key) or f"counties_sc.{key}")
    return None


def county_owed(raw: Optional[dict], source: Optional[str]) -> bool:
    """A state lien row whose tax_owed is a county roll's balance, filed under the county's name."""
    to = raw.get("tax_owed") if isinstance(raw, dict) else None
    return (is_state_lien_source(source) and isinstance(to, dict)
            and to.get("kind") == "delinquent_tax" and _county_name(str(to.get("source") or "")))
