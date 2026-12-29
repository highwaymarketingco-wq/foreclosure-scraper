"""Value-floor, spread and per-owner labels on the as-is figures. Labels only: no score, tier or
rank reads them; the dashboard sorts a below-floor row lower inside its own tier.

  raw['calc']    under_value_floor, value_floor      county as-is value under the floor
  raw['equity']  owners_named, owners_complete, per_owner_as_is, per_owner_note,
                 under_per_owner_caution, under_spread_floor

As-is value is the county's own value (calc.as_is_source), never an after-repair value.
Nothing is guessed: a parcel whose heirs were not counted has no per-owner figure, and an owner
list that may be incomplete gives an upper limit, labelled as one.
"""
from __future__ import annotations

import re
from typing import Optional

from .lead_settings import value as setting
from .signal_freshness import owner_names_a_death

CALC_KEYS = ("under_value_floor", "value_floor")
EQUITY_KEYS = ("owners_named", "owners_complete", "per_owner_as_is", "per_owner_note",
               "under_per_owner_caution", "under_spread_floor")

NOTE_EVEN = "even split among the owners named on the row; shares not on record"
NOTE_AT_MOST = "at most this: there may be more owners than the row names"
NOTE_HEIRS_UNKNOWN = "unknown: heirs not counted"
NOTE_NO_OWNER = "unknown: no owner name on the row"

#: wording that says the name list is not the whole list
_MORE_OWNERS_RE = re.compile(r"\bET\.?\s*(AL|UX|VIR)\b|\bETAL\b|\bETUX\b|&|\bAND\b|\bOTHERS\b", re.I)


def value_floor_fields(as_is_value) -> dict:
    """{} at or above the floor, or with no as-is value."""
    floor = setting("value_floor_as_is")
    if not as_is_value or as_is_value <= 0 or as_is_value >= floor:
        return {}
    return {"under_value_floor": True, "value_floor": floor}


def owners_on_row(li) -> tuple[int, bool, bool]:
    """(names on the row, is that the whole list, is this an estate)."""
    from .call_ready import owner_kind           # lazy: call_ready imports the scorer
    raw = li.raw if isinstance(li.raw, dict) else {}
    heirs = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else {}
    named = heirs.get("heir_names")
    name = str(li.owner_name or "")
    parts = [p for p in name.split(";") if p.strip()]
    n = max(len(named) if isinstance(named, list) else 0, len(parts))
    estate = bool(heirs) or owner_names_a_death(name)
    if not estate and parts and owner_kind(li) == "entity":
        return 1, True, False                    # the company is the one owner of record
    complete = bool(n) and not estate and not any(_MORE_OWNERS_RE.search(p) for p in parts)
    return n, complete, estate


def per_owner_fields(li, value_as_is, as_is_value=None, evidenced: bool = False) -> dict:
    """The per-owner and spread fields for an equity block with an as-is equity figure."""
    if value_as_is is None:
        return {}
    out: dict = {}
    n, complete, estate = owners_on_row(li)
    out["owners_named"], out["owners_complete"] = n, complete
    # one name on an estate parcel is the person who died, not an heir
    if not n:
        out.update(per_owner_as_is=None, per_owner_note=NOTE_NO_OWNER)
    elif estate and n < 2:
        out.update(per_owner_as_is=None, per_owner_note=NOTE_HEIRS_UNKNOWN)
    else:
        each = round(value_as_is / n, -2)
        out.update(per_owner_as_is=each, per_owner_note=NOTE_EVEN if complete else NOTE_AT_MOST)
        # an upper limit under the line is still under the line
        if each < setting("equity_per_owner_caution"):
            out["under_per_owner_caution"] = True
    # Spread = value less debts and costs, so it is never above the equity. Equity under the floor
    # on a recorded debt, or a whole value under it, puts the spread under it too.
    floor = setting("spread_floor")
    if (evidenced and value_as_is < floor) or (as_is_value and as_is_value < floor):
        out["under_spread_floor"] = True
    return out
