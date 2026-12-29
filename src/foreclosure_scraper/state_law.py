"""The one table of NC and SC state law values the code computes with (rules 92 and 94).

Values and citations are those of docs/DPA_LEAD_RULES.md section 5 (from docs/law/). A value the
board uses that is NOT law is listed separately as a board convention, so it is never shown or
cited as statute. Import from here; do not restate a number elsewhere.
"""
from __future__ import annotations

import re
from pathlib import Path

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

# ---- the full reference table (rule 92) -----------------------------------------------------
# Every value of the rule book's section 5, read from the file so the two cannot drift apart.
# Section 5.3 items (what the law files could not confirm) carry value None.

RULES_PATH = Path(__file__).resolve().parents[2] / "docs" / "DPA_LEAD_RULES.md"
_STATES = {"North Carolina": "NC", "South Carolina": "SC"}


def load_state_law(path: Path | str = RULES_PATH) -> list[dict]:
    """[{state, topic, value, citation, confirmed}] in rule-book order."""
    text = Path(path).read_text()
    section = text.split("\n## 5.", 1)[1].split("\n## 6.", 1)[0]
    out: list[dict] = []
    part = state = group = ""
    for line in section.splitlines():
        if line.startswith("### "):
            part = line[4:5] and line[4:].split()[0]        # "5.1", "5.2", "5.3"
            state = next((v for k, v in _STATES.items() if k in line), "")
        elif line.startswith("**") and line.endswith("**"):
            group = line.strip("*")
            if part == "5.3":
                state = _STATES.get(group, state)
        elif part in ("5.1", "5.2") and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) != 3 or cells[0] in ("Value", "") or set(cells[0]) <= {"-", ":"}:
                continue
            topic, value, citation = (c.replace("**", "") for c in cells)
            out.append({"state": state, "group": group, "topic": topic, "value": value,
                        "citation": citation, "confirmed": True})
        elif part == "5.3":
            m = re.match(r"^(\d+)\. (.*)$", line)
            if m and state:
                out.append({"state": state, "group": "not confirmed", "topic": m.group(2), "value": None,
                            "citation": f"{state} list, item {m.group(1)}", "confirmed": False})
    if not out:
        raise ValueError(f"no state-law rows found in {path}")
    return out


def render(rows: list[dict], state: str | None = None) -> str:
    lines = ["State law values (research reference, not legal advice; source: DPA_LEAD_RULES.md section 5)"]
    for r in rows:
        if state and r["state"] != state:
            continue
        lines.append(f"{r['state']} | {r['topic']} | {r['value'] or 'not confirmed'} | {r['citation']}")
    return "\n".join(lines)
