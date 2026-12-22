#!/usr/bin/env python3
"""Has this already been done? Ask before starting a source, backfill or investigation.

  .venv/bin/python scripts/check_done_ledger.py "Wake rollback_exposure"
  .venv/bin/python scripts/check_done_ledger.py "Greenville SC comps" --json

Answers one of:
  IN PROGRESS  a lane in the newest docs/reports/fleet_lanes_*.md is on it (names the machine)
  CLOSED       the ledger has a wall, dead end or declined entry for it: do not redo
  DONE         the ledger records it finished, or the gap matrix has the cell at 100% of target
  OPEN         nothing found

Reads docs/DONE_LEDGER.md, the lane table and the newest gap matrix JSON. Never reads the board.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_done_ledger import LEDGER, latest_gap_matrix, parse_ledger  # noqa: E402

CLOSED_KINDS = ("dead-end", "wall")
MACHINE_RX = re.compile(r"^#{2,4}\s+(Mac|VM\d|16GB laptop|laptop16|Laptop)\b", re.I)


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def parse_query(query: str, counties: set[str]) -> tuple[str, str, str]:
    """(county, state, subject) from '<county> [NC|SC] <signal or source>'."""
    words = query.replace(",", " ").split()
    county = state = ""
    for n in (2, 1):
        cand = " ".join(words[:n]).lower()
        if len(words) >= n and cand in counties:
            county, words = cand.title(), words[n:]
            break
    if words and words[0].upper() in ("NC", "SC"):
        state, words = words[0].upper(), words[1:]
    if words and words[0].lower() == "county":
        words = words[1:]
    return county, state, " ".join(words)


def gap_cells(path: Path | None) -> tuple[list[dict], str]:
    if not path or not path.exists():
        return [], ""
    m = json.loads(path.read_text())
    H = m["cells"]["header"]
    return [dict(zip(H, r)) for r in m["cells"]["rows"]], m.get("date", "")


def county_in_row(county: str, row: dict) -> bool:
    c = county.lower()
    field = row["county"].lower()
    if field == c:
        return True
    listed = tokens(field) | {t.rsplit("-", 1)[0] for t in row["note"].lower().split() if "-" in t}
    return "counties" in field and c in listed


def ledger_matches(rows: list[dict], county: str, state: str, subject: str) -> tuple[list[dict], list[dict]]:
    """(rows about this county, general rows with no county) whose text covers the subject."""
    want = tokens(subject)
    exact, general = [], []
    for r in rows:
        if want and not want <= tokens(" ".join((r["subject"], r["note"], r["evidence"]))):
            continue
        if state and r["state"] and r["state"] != state:
            continue
        if county and county_in_row(county, r):
            exact.append(r)
        elif not county or r["county"] in ("", "all") or r["county"].endswith(": all"):
            general.append(r)
    return exact, general


# A lane-table row whose outcome or status cell says it ended is not a running lane.
ENDED_RX = re.compile(r"\b(retired|stopped|self-stopped|done|finished|not run)\b", re.I)


def lane_matches(path: Path | None, county: str, subject: str) -> list[dict]:
    """Lanes in the lane table that name this subject, and this county or the whole board."""
    if not path or not path.exists():
        return []
    want = tokens(subject)
    out, machine, header = [], "", []
    for line in path.read_text().splitlines():
        m = MACHINE_RX.match(line)
        if m:
            # a heading that says the lane ended ("VM2: ... retired") describes no running lane
            machine = "" if ENDED_RX.search(line) else m.group(1)
            continue
        if line.startswith("#"):
            machine = ""
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if any(c.lower() == "machine" for c in cells):
                header = [c.lower() for c in cells]
                continue
            if header and len(cells) == len(header) and not set(line) <= set("|- :"):
                rec = dict(zip(header, cells))
                text = " ".join(rec.get(k, "") for k in ("lane", "county", "field"))
                if ENDED_RX.search(rec.get("outcome", "") + " " + rec.get("status", "")):
                    continue   # the table itself says this lane is over
                if _lane_hit(text, want, county):
                    out.append({"machine": rec.get("machine", ""), "lane": rec.get("lane", "")[:80]})
            continue
        header = []
        if not machine:
            continue
        for seg in re.split(r"(?=`[\w./-]+\.(?:py|sh))", line):
            m2 = re.match(r"`([^`]+)`", seg)
            if m2 and _lane_hit(seg[:200], want, county):
                out.append({"machine": machine, "lane": m2.group(1)[:80]})
    return out


def _lane_hit(text: str, want: set[str], county: str) -> bool:
    have = tokens(text)
    if not want or not want <= have:
        return False
    return not county or county.lower() in text.lower() or "boardwide" in have


def check(query: str, ledger: Path = LEDGER, lanes: Path | None = None,
          matrix: Path | None = None) -> dict:
    lanes = lanes if lanes is not None else _latest(REPO / "docs" / "reports", "fleet_lanes_*.md")
    matrix = matrix if matrix is not None else latest_gap_matrix()
    cells, matrix_date = gap_cells(matrix)
    counties = {str(c["county"]).lower() for c in cells}
    rows = parse_ledger(ledger)
    for r in rows:
        if r["county"] and " " not in r["county"]:
            counties.add(r["county"].lower())
        elif "counties:" in r["county"]:
            counties |= {c.lower() for c in r["county"].split(":", 1)[1].split()}
    county, state, subject = parse_query(query, counties)
    exact, general = ledger_matches(rows, county, state, subject)
    running = lane_matches(lanes, county, subject)
    col = re.sub(r"[^a-z0-9]+", "_", subject.lower()).strip("_")
    mcells = [c for c in cells if county and str(c["county"]).lower() == county.lower()
              and (not state or c["state"] == state) and (c["column"] == col or (col and col in c["column"]))]
    exact_cell = [c for c in mcells if c["column"] == col] or mcells
    at_target = [c for c in exact_cell if int(c["applicable"] or 0) and int(c["target"] or 0) >= int(c["applicable"] or 0)]
    want = tokens(subject)
    closed = [r for r in exact if r["kind"] in CLOSED_KINDS and want <= tokens(r["subject"])]
    matrix_closed = bool(exact_cell) and all(
        str(c["gap_class"]).startswith(("walled", "declined", "no source")) for c in exact_cell)
    closed += [r for r in general if r["kind"] in CLOSED_KINDS and r["status"] in ("permanently excluded",)]
    done = [r for r in exact if r not in closed]
    if running:
        verdict = "IN PROGRESS on " + ", ".join(sorted({x["machine"] for x in running}))
        if closed or matrix_closed:
            verdict += " (WARNING: the ledger has this closed; it may be rework)"
        elif at_target:
            verdict += " (WARNING: the gap matrix already has it at 100% of target)"
    elif closed or matrix_closed:
        verdict = "CLOSED (do not redo)"
    elif at_target or done:
        verdict = "DONE"
    else:
        verdict = "OPEN"
    return {
        "query": query, "county": county, "state": state, "subject": subject, "verdict": verdict,
        "running": running, "closed": closed[:8], "done": done[:8], "related": general[:5],
        "matrix_date": matrix_date,
        "matrix": [{"column": c["column"], "state": c["state"], "applicable": c["applicable"],
                    "target_pct": c["target_pct"], "gap_class": str(c["gap_class"])[:90]}
                   for c in exact_cell[:6]],
    }


def _latest(directory: Path, pattern: str) -> Path | None:
    files = sorted(directory.glob(pattern))
    return files[-1] if files else None


def render(res: dict) -> str:
    out = [f"{res['verdict']}: {res['county'] or '(any county)'} {res['state']} {res['subject']}".rstrip()]
    for x in res["running"]:
        out.append(f"  running on {x['machine']}: {x['lane']}")
    for label, key in (("closed", "closed"), ("done", "done"), ("related", "related")):
        for r in res[key]:
            out.append(f"  {label}: {r['date'] or 'undated'} {r['kind']} [{r['evidence']}] {r['note'][:110]}")
    for c in res["matrix"]:
        out.append(f"  gap matrix {res['matrix_date']}: {c['column']} {c['state']} "
                   f"{c['target_pct']}% of {c['applicable']} ({c['gap_class'] or 'at target'})")
    if res["verdict"] == "OPEN":
        out.append("  nothing in the ledger, lane table or gap matrix; add a ledger line when you finish")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("query", help='"<county> <signal or source>", for example "Wake rollback_exposure"')
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = check(args.query)
    print(json.dumps(res, indent=1) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
