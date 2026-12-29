"""The money and size settings of the lead board, in one place, with whose number each one is.

Source: docs/DPA_LEAD_RULES.md section 4 (the setting numbers below) and the owner decisions of
2026-12-27. "decided" = the owner decided it. "proposal" = a default drawn from the course
speakers that the owner has not decided. "board" = the board's own figure, no speaker gave it.
None of the speakers' costs or times are North Carolina or South Carolina costs.

Imports nothing from the package, so every module can read it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Setting:
    value: Any
    status: str                     # "decided" | "proposal" | "board"
    whose: str
    number: int | None = None       # row in docs/DPA_LEAD_RULES.md section 4
    other: dict = field(default_factory=dict)   # stricter / looser figures and whose they are


SETTINGS: dict[str, Setting] = {
    # ---- resale and costs ---------------------------------------------------
    "resale_pct_of_as_is": Setting(
        0.85, "decided", "owner 2026-12-27; the book says 85 to 90 cents", 28,
        {"stricter": "0.75 to 0.80 (partner B plans on 80%; listing staff 80 to 85)",
         "looser": "0.90"}),
    "selling_cost_pct": Setting(
        0.07, "proposal", "partner B, staff adviser", 29,
        {"stricter": "0.10 (founder, about)", "looser": "0.06"}),
    # ---- offer band (labels and the as-is deal verdict; the board makes no offer) ----
    "offer_low_pct": Setting(0.10, "proposal", "the book's range, 10 to 50 cents on the as-is dollar"),
    "offer_target_pct": Setting(0.30, "proposal", "partner B's scale (about 30% with around four heirs)"),
    "offer_max_pct": Setting(0.50, "proposal", "the book's range; partner B for a clean sole owner"),
    "cleanup_cost": Setting(5000.0, "board", "flat mow, trim and haul; the board's own figure"),
    # ---- value floor, spread, owners: sorting labels only, never a reject -------
    "value_floor_as_is": Setting(
        80_000, "decided", "owner (rule 1.0 item 7), from partner A's $80K to $90K", 10,
        {"stricter": "$200K or $250K (founder's list filters)",
         "looser": "$40K (founder's 'not even free' line)"}),
    "spread_floor": Setting(
        50_000, "decided", "owner (rule 1.0 item 7); triage sheet and partner B's base hit", 12,
        {"stricter": "$100K (founder, partner A)", "looser": "$20K (a guest operator)"}),
    "equity_per_owner_caution": Setting(50_000, "proposal", "partner A", 9),
    "owner_count_caution": Setting(
        5, "proposal", "the spec's bands; partner C says about five is fine", 8,
        {"stricter": "3 (staff adviser) or 4 (founder today)", "looser": "15 (triage sheet)"}),
    "owner_count_strong_caution": Setting(10, "proposal", "the spec's bands", 8),
    # ---- two lanes (lane_scores.py): share of each lane and county that is shortlisted
    "shortlist_pct": Setting(
        0.15, "proposal", "founder's test of a vendor score, above about the 85th percentile", 24,
        {"stricter": "0.10 (founder's first figure, the 90th percentile)"}),
    # ---- cure cost and time: slots. Shown as speakers' figures; no row uses them yet ----
    "cure_cost_affidavit": Setting((5_000, 5_000), "proposal", "founder, spoken", 30),
    "cure_cost_probate": Setting((5_000, 10_000), "proposal", "founder, spoken", 30),
    "cure_cost_litigation": Setting((25_000, None), "proposal", "founder, spoken", 30),
    "cure_cost_triage_bands": Setting(
        {"clean_under": 2_500, "caution_to": 25_000, "hard_stop_from": 25_000},
        "proposal", "triage sheet", 30),
    "cure_time_founder_days": Setting((120, 150), "proposal", "founder, target", 31),
    "cure_time_triage_days": Setting(
        {"clean_under": 60, "hard_stop_over": 180}, "proposal", "triage sheet", 31),
    "cure_time_guest_operator_days": Setting(
        (365, 730), "proposal", "a guest operator in NC, one operator's average", 31),
}


def value(name: str) -> Any:
    return SETTINGS[name].value
