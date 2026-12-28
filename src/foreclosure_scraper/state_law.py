"""The one table of NC and SC state law values the code computes with (rules 92 and 94).

Values and citations are those of docs/DPA_LEAD_RULES.md section 5 (from docs/law/). A value the
board uses that is NOT law is listed separately as a board convention, so it is never shown or
cited as statute. Import from here; do not restate a number elsewhere.
"""
from __future__ import annotations

# ---- statute -------------------------------------------------------------------------------

#: NC upset-bid period, restarting with every upset bid. Runs from the filing of the report of
#: sale. G.S. 45-21.27 (mortgage), 1-339.25 / 1-339.64 / 105-374(o) (judicial and tax sales).
NC_UPSET_PERIOD_DAYS = 10
#: The report of sale is due within this many days of the sale. G.S. 45-21.26. A period counted
#: from the SALE date can therefore end up to this much later than sale + the upset period.
NC_REPORT_OF_SALE_DAYS = 5
#: SC: bidding stays open this long only when a deficiency is sought. S.C. Code 15-39-720, -760.
SC_DEFICIENCY_BIDDING_DAYS = 30
#: SC tax sale redemption, 12 months. S.C. Code 12-51-90.
SC_TAX_REDEMPTION_DAYS = 365

CITATIONS: dict[str, str] = {
    "NC_UPSET_PERIOD_DAYS": "G.S. 45-21.27; 1-339.25; 1-339.64; 105-374(o)",
    "NC_REPORT_OF_SALE_DAYS": "G.S. 45-21.26",
    "SC_DEFICIENCY_BIDDING_DAYS": "S.C. Code 15-39-720, 15-39-760",
    "SC_TAX_REDEMPTION_DAYS": "S.C. Code 12-51-90",
}

# ---- board conventions (settings, NOT law) -------------------------------------------------

#: How long after its sale date a row is still kept and counted as an unfinished sale: covers
#: the report of sale, the upset period and confirmation paperwork. It never states that an
#: upset-bid window is open; only NC_UPSET_PERIOD_DAYS or a published close date does.
SALE_GRACE_DAYS: dict[str, int] = {"NC": 14, "SC": 14}
#: The same idea for the distress score, where SC (no upset bid) stops counting sooner.
SCORE_STALE_GRACE_DAYS: dict[str, int] = {"NC": 14, "SC": 7}
