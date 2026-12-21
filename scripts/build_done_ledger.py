#!/usr/bin/env python3
"""Build docs/DONE_LEDGER.md: one line per completed piece of work.

Sources: git log, docs/HANDOFF.md "DONE" items, docs/reports/, the session memory directory
(foreclosure project notes only), Hermes kanban done tasks, the walls register, the declined
registry, the verification ledgers and the latest gap matrix. Read-only on all of them; never
touches the board.

The "Manual entries" block of an existing ledger is kept as is. Everything below it is rebuilt.

  .venv/bin/python scripts/build_done_ledger.py            # rebuild the ledger
  .venv/bin/python scripts/build_done_ledger.py --rework   # also print the rework scan
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LEDGER = REPO / "docs" / "DONE_LEDGER.md"
MEMORY_DIR = Path.home() / ".claude" / "projects" / "-Users-cashhigh-Desktop" / "memory"
HERMES = Path.home() / ".local" / "bin" / "hermes"
MANUAL_START = "<!-- manual:start -->"
MANUAL_END = "<!-- manual:end -->"
HEADER = "| date | kind | state | county | subject | status | evidence | note |"

#: commit subjects that are routine data movement, not a piece of work
ROUTINE = re.compile(
    r"^(verification hand-off|mac stealth hand-off|sos_agent hand-off|board checkpoint|"
    r"docs: regenerate|data: accumulated|daily vision|Scheduled land-records|"
    r"VM->origin patch-export|Verification sweep led|Merge |wip\b)", re.I)

#: county names that are also ordinary words in a slug or title
AMBIGUOUS = {"person", "union", "lee", "clay", "jones", "martin", "orange", "new", "wilson",
             "franklin", "lincoln", "polk", "nash", "pitt"}

#: a memory note must mention one of these (or a county) to be treated as project work
PROJECT_WORDS = {
    "tax", "lien", "liens", "rod", "probate", "jail", "comps", "deed", "gis", "board", "verifier",
    "wall", "waf", "captcha", "turnstile", "backfill", "scraper", "enrichment", "gap", "matrix",
    "divorce", "marriage", "vacant", "rollback", "incarceration", "bop", "qpaybill", "catalis",
    "cchs", "ecourts", "sos", "heir", "estate", "obituary", "code", "condemned", "foreclosure",
    "vm", "vm1", "vm2", "vm3", "manifest", "dedupe", "ledger", "parcel", "bankruptcy", "eviction",
    "skiptrace", "phone", "email", "valuation", "arv", "ocr", "pipeline", "hermes", "kanban",
    "munis", "qpublic", "avenu", "bttaxpayerportal", "corebtpay", "audit", "assessor", "voter",
}

SUBJECT_WORDS = [
    "tax_lien", "tax_aging", "multiyear_tax", "rollback_exposure", "code_enforcement",
    "marriage_license", "vacant_lot", "deed_chain", "deed_ref", "gis_attrs", "jail_booking",
    "jail", "probate", "comps", "divorce", "incarceration", "bop_federal", "qpaybill", "liens",
    "rod", "sos", "obituary", "heir", "estate", "elderly_disabled", "condemned", "bankruptcy",
    "eviction", "lis_pendens", "foreclosure", "phone", "email", "usps_vacancy", "vacancy",
    "assessed_value", "tax", "catalis", "cchs", "ecourts", "ncnotices", "public_index",
]

KIND_RULES = [
    ("wall", r"wall|waf|captcha|turnstile|blocked|403|cloudflare|cloudfront|login"),
    ("dead-end", r"dead_?end|deadend|declined|not_a_bug|false_gap|false_positive|exhausted|"
                 r"wont|cannot|no_source|zero_yield|misclassif"),
    ("bug-fix", r"\bfix(ed)?\b|_fix_|_fix$|bug|hang|crash|regress|race|tear|oom"),
    ("backfill", r"backfill|landed|landing|sweep|round\d|filled"),
    ("source-built", r"built|build|shipped|registered|enabled|wired|scraper|verifier|reader"),
]

SCRUB = [
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<addr>"),
    (re.compile(r"/Users/[\w.-]+"), "~"),
]


def scrub(text: str, limit: int = 170) -> str:
    text = " ".join(str(text or "").split()).replace("|", "/")
    for rx, sub in SCRUB:
        text = rx.sub(sub, text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def load_counties() -> dict[str, set[str]]:
    """{lowercase county name: {states}} from the newest gap matrix; empty if there is none."""
    out: dict[str, set[str]] = defaultdict(set)
    gm = latest_gap_matrix()
    if gm:
        for key in json.loads(gm.read_text()).get("rows_by_county", {}):
            if "|" in key:
                st, county = key.split("|", 1)
                out[county.lower()].add(st.upper())
    return out


def latest_gap_matrix(directory: Path | None = None) -> Path | None:
    files = sorted((directory or REPO / "docs" / "gap_matrix").glob("gap_matrix_20*.json"))
    return files[-1] if files else None


def find_place(text: str, counties: dict[str, set[str]]) -> tuple[str, str]:
    """(state, county) named in a slug or title; ('', '') when none is recognisable."""
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    state = ""
    for i, tok in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in counties and (tok not in AMBIGUOUS or nxt in ("nc", "sc", "county")):
            states = counties[tok]
            if nxt in ("nc", "sc"):
                state = nxt.upper()
            elif len(states) == 1:
                state = next(iter(states))
            return state, tok.title()
    for tok in tokens:
        if tok in ("nc", "sc"):
            return tok.upper(), ""
    return "", ""


def find_subject(text: str) -> str:
    low = re.sub(r"[^a-z0-9]+", "_", text.lower())
    hits = [w for w in SUBJECT_WORDS if re.search(rf"(^|_){w}(_|$)", low)]
    # drop a short word when a longer hit already contains it (tax inside tax_lien)
    hits = [h for h in hits if not any(h != o and h in o for o in hits)]
    return ",".join(hits[:3])


def find_kind(text: str, default: str = "investigation") -> str:
    low = text.lower()
    for kind, rx in KIND_RULES:
        if re.search(rx, low):
            return kind
    return default


def row(d: str, kind: str, state: str, county: str, subject: str, status: str, evidence: str,
        note: str) -> dict:
    return {"date": d or "", "kind": kind, "state": state, "county": county,
            "subject": scrub(subject, 60), "status": status, "evidence": scrub(evidence, 90),
            "note": scrub(note)}


def from_git(counties) -> list[dict]:
    try:
        log = subprocess.run(["git", "-C", str(REPO), "log", "--format=%h|%ad|%s", "--date=short"],
                             capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in log.splitlines():
        parts = line.split("|", 2)
        if len(parts) != 3 or ROUTINE.search(parts[2]):
            continue
        h, d, subj = parts
        st, county = find_place(subj, counties)
        out.append(row(d, find_kind(subj, "change"), st, county, find_subject(subj), "done",
                       f"commit {h}", subj))
    return out


def from_handoff(counties) -> list[dict]:
    path = REPO / "docs" / "HANDOFF.md"
    if not path.exists():
        return []
    out = []
    for m in re.finditer(r"^\s*(\d+)\.\s+\*\*DONE \((\d{4}-\d{2}-\d{2})[^)]*\)\.?\s*(.+?)\*\*",
                         path.read_text(), re.M):
        num, d, text = m.groups()
        st, county = find_place(text, counties)
        out.append(row(d, find_kind(text, "change"), st, county, find_subject(text), "done",
                       f"HANDOFF item {num}", text))
    return out


def from_reports(counties) -> list[dict]:
    out = []
    for p in sorted((REPO / "docs" / "reports").glob("*.md")):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", p.name)
        first = next((ln.lstrip("# ").strip() for ln in p.read_text().splitlines() if ln.strip()), "")
        st, county = find_place(p.stem, counties)
        out.append(row(m.group(1) if m else "", "investigation", st, county, find_subject(p.stem),
                       "done", f"docs/reports/{p.name}", first))
    return out


def memory_is_project(slug: str, counties) -> bool:
    tokens = set(re.findall(r"[a-z0-9]+", slug.lower()))
    return bool(tokens & PROJECT_WORDS) or any(t in counties and t not in AMBIGUOUS for t in tokens)


def from_memory(counties, directory: Path = MEMORY_DIR) -> list[dict]:
    out = []
    if not directory.is_dir():
        return out
    for p in sorted(directory.glob("project_*.md")):
        slug = p.stem[len("project_"):]
        if not memory_is_project(slug, counties):
            continue
        head = p.read_text(errors="replace")[:1500]
        desc = re.search(r'^description:\s*"?(.*?)"?\s*$', head, re.M)
        m = re.search(r"(\d{4}-\d{2}-\d{2})", slug) or re.search(r"modified:\s*(\d{4}-\d{2}-\d{2})", head)
        st, county = find_place(slug, counties)
        kind = find_kind(slug)
        status = {"wall": "wall confirmed", "dead-end": "closed, do not redo"}.get(kind, "done")
        out.append(row(m.group(1) if m else "", kind, st, county, find_subject(slug) or slug[:50],
                       status, f"memory {p.stem}", desc.group(1) if desc else slug.replace("_", " ")))
    index = directory / "MEMORY.md"
    if index.exists():
        for line in index.read_text().splitlines():
            m = re.match(r"- Dead ends[^:]*:\s*(.+)", line)
            if m:
                for item in re.split(r",\s*(?![^()\[]*[)\]])", m.group(1)):
                    item = re.sub(r"\[\[|\]\]|\*\*", "", item).strip(" .")
                    if item and not item.startswith("NC eCourts estates WAF REMOVED"):
                        st, county = find_place(item, counties)
                        out.append(row("", "dead-end", st, county, find_subject(item) or item[:50],
                                       "closed, do not redo", "MEMORY.md dead-ends list", item))
            if "Permanently excluded sources" in line:
                for name in ("HUD", "SC voter data", "NC judicial-sale law"):
                    out.append(row("2026-12-19", "dead-end", "", "", name, "permanently excluded",
                                   "memory reference_permanently_excluded_sources",
                                   "owner-confirmed; never count as remaining work"))
    return out


def hermes_tasks() -> list[dict]:
    if not HERMES.exists():
        return []
    try:
        res = subprocess.run([str(HERMES), "kanban", "list", "--archived", "--json"],
                             capture_output=True, text=True, timeout=120)
        data = json.loads(res.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return data if isinstance(data, list) else data.get("tasks", [])


def from_hermes(counties, tasks=None) -> list[dict]:
    out = []
    for t in tasks if tasks is not None else hermes_tasks():
        if t.get("status") != "done":
            continue
        ts = t.get("completed_at") or t.get("created_at")
        d = date.fromtimestamp(int(ts)).isoformat() if str(ts).isdigit() else ""
        title = t.get("title", "")
        st, county = find_place(title, counties)
        out.append(row(d, find_kind(title), st, county, find_subject(title), "done",
                       f"hermes {t.get('id')}", title))
    return out


def from_walls() -> list[dict]:
    path = REPO / "docs" / "walls_register.json"
    if not path.exists():
        return []
    out = []
    for c in json.loads(path.read_text()).get("cards", []):
        place = c.get("place", "")
        st = "NC" if "North Carolina" in place or " NC" in place else "SC" if "South Carolina" in place or " SC" in place else ""
        out.append(row("", "wall", st, "", c.get("name", ""), f"wall confirmed (kind {c.get('kind')})",
                       f"walls_register card {c.get('id')}", f"{place}: {c.get('wall', '')}"))
    return out


def from_declined() -> list[dict]:
    path = REPO / "docs" / "gap_matrix" / "declined_registry.json"
    if not path.exists():
        return []
    groups: dict = defaultdict(lambda: {"counties": [], "date": ""})
    for e in json.loads(path.read_text()).get("entries", []):
        g = groups[(e.get("state") or "", e.get("column") or "", (e.get("reason") or "")[:140])]
        g["counties"].append(e.get("county") or "all")
        g["date"] = max(g["date"], e.get("confirmed_date") or "")
    out = []
    for (st, col, reason), g in sorted(groups.items()):
        cs = sorted(set(g["counties"]))
        county = cs[0] if len(cs) == 1 else f"{len(cs)} counties: " + " ".join(cs)
        out.append({"date": g["date"], "kind": "dead-end", "state": st,
                    "county": county.replace("|", "/"), "subject": col,
                    "status": "declined, no path", "evidence": "declined_registry.json",
                    "note": scrub(reason)})
    return out


def from_verification() -> list[dict]:
    d = REPO / "docs" / "handoff" / "verification"
    if not d.is_dir():
        return []
    return [row("", "source-built", "", "", p.stem, "verifier running",
                f"docs/handoff/verification/{p.name}", "verification ledger exists for this signal")
            for p in sorted(d.iterdir()) if not p.name.startswith(".")]


def from_gap_matrix() -> list[dict]:
    gm = latest_gap_matrix()
    if not gm:
        return []
    m = json.loads(gm.read_text())
    H = m["cells"]["header"]
    i = {k: H.index(k) for k in ("state", "county", "column", "applicable", "target", "gap_class")}
    full: dict[str, list[str]] = defaultdict(list)
    for r in m["cells"]["rows"]:
        a, t = int(r[i["applicable"]] or 0), int(r[i["target"]] or 0)
        if a and t >= a:
            full[r[i["column"]]].append(f"{r[i['county']]}-{r[i['state']]}")
    d = m.get("date", "")
    out = []
    for col, cs in sorted(full.items()):
        out.append({"date": d, "kind": "backfill", "state": "", "county": f"{len(cs)} counties",
                    "subject": col, "status": "at 100% of target", "evidence": f"gap_matrix {gm.name}",
                    "note": scrub(" ".join(sorted(cs)), 400)})
    return out


def fmt(r: dict) -> str:
    return "| " + " | ".join(r[k] for k in ("date", "kind", "state", "county", "subject", "status",
                                             "evidence", "note")) + " |"


def parse_ledger(path: Path = LEDGER) -> list[dict]:
    """Every table row of a ledger file, manual and generated alike."""
    rows = []
    if not path.exists():
        return rows
    keys = ("date", "kind", "state", "county", "subject", "status", "evidence", "note")
    for line in path.read_text().splitlines():
        if not line.startswith("| ") or line.startswith("| date ") or line.startswith("| ---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == len(keys):
            rows.append(dict(zip(keys, cells)))
    return rows


def manual_block(path: Path = LEDGER) -> str:
    if path.exists():
        text = path.read_text()
        if MANUAL_START in text and MANUAL_END in text:
            return text.split(MANUAL_START, 1)[1].split(MANUAL_END, 1)[0].strip("\n")
    return HEADER + "\n|---|---|---|---|---|---|---|---|"


def build(out_path: Path = LEDGER) -> dict[str, int]:
    counties = load_counties()
    sections = [
        ("Permanent exclusions, dead ends and declined cells (do not redo)",
         [r for r in from_memory(counties) if r["kind"] == "dead-end"] + from_declined()),
        ("Walls confirmed", from_walls() + [r for r in from_memory(counties) if r["kind"] == "wall"]),
        ("Completed work recorded in session memory",
         [r for r in from_memory(counties) if r["kind"] not in ("dead-end", "wall")]),
        ("HANDOFF items marked DONE", from_handoff(counties)),
        ("Hermes kanban tasks done", from_hermes(counties)),
        ("Reports", from_reports(counties)),
        ("Verifiers running", from_verification()),
        ("County x signal at 100% of target (gap matrix)", from_gap_matrix()),
        ("Commits (routine data hand-offs left out)", from_git(counties)),
    ]
    counts = {title: len(rows) for title, rows in sections}
    lines = [
        "# Done ledger",
        "",
        "One line per completed piece of work. **Check this before starting any source, backfill or",
        "investigation**, and add a line under Manual entries when you finish one.",
        "",
        "Ask it a question: `.venv/bin/python scripts/check_done_ledger.py \"<county> <signal or source>\"`",
        "",
        f"Rebuilt {date.today().isoformat()} by `scripts/build_done_ledger.py`. Rebuilding keeps the Manual",
        "entries block and regenerates the rest.",
        "",
        "## Manual entries",
        "",
        MANUAL_START,
        manual_block(out_path),
        MANUAL_END,
    ]
    for title, rows in sections:
        rows = sorted(rows, key=lambda r: (r["date"] or "0", r["subject"]), reverse=True)
        lines += ["", f"## {title} ({len(rows)})", "", HEADER, "|---|---|---|---|---|---|---|---|"]
        lines += [fmt(r) for r in rows]
    out_path.write_text("\n".join(lines) + "\n")
    counts["Manual entries"] = len([ln for ln in manual_block(out_path).splitlines()
                                    if ln.startswith("| ") and not ln.startswith(("| date", "|---"))])
    return counts


def rework_scan(rows: list[dict], tasks: list[dict], today: date | None = None, days: int = 30) -> list[str]:
    """Places where the same county x subject was closed and then worked again.

    A finding needs a named county and a named subject on both sides, so it is a list of
    candidates to read, not a verdict."""
    today = today or date.today()
    cutoff = (today - timedelta(days=days)).isoformat()
    closed = defaultdict(list)
    work = defaultdict(list)
    for r in rows:
        if not r["county"] or not r["subject"] or " " in r["county"]:
            continue
        for subj in r["subject"].split(","):
            key = (r["county"].lower(), subj)
            if r["kind"] in ("dead-end", "wall"):
                closed[key].append(r)
            if r["date"] >= cutoff and r["evidence"].startswith(("commit", "hermes")):
                work[key].append(r)
    findings = []
    for key, recent in sorted(work.items()):
        prior = [c for c in closed.get(key, []) if c["date"] and c["date"] < min(x["date"] for x in recent)]
        if prior:
            findings.append(f"{key[0].title()} {key[1]}: closed {prior[0]['date']} ({prior[0]['evidence']}), "
                            f"worked again {len(recent)}x since {cutoff}: "
                            + "; ".join(f"{x['date']} {x['evidence']}" for x in recent[:4]))
        dates = sorted({x["date"] for x in recent})
        if len(recent) >= 3 and len(dates) >= 2:
            findings.append(f"{key[0].title()} {key[1]}: {len(recent)} separate pieces of work on "
                            f"{len(dates)} days since {cutoff}: "
                            + "; ".join(f"{x['date']} {x['evidence']}" for x in recent[:5]))
    titles = defaultdict(list)
    for t in tasks:
        norm = re.sub(r"\(.*?\)|round \d+|\d+/\d+|[^a-z ]", " ", t.get("title", "").lower())
        titles[" ".join(norm.split()[:6])].append(t)
    for norm, ts in sorted(titles.items()):
        if len(ts) >= 2 and norm:
            findings.append(f"Hermes: {len(ts)} tasks with the same opening words '{norm}': "
                            + ", ".join(str(t.get("id")) for t in ts[:6]))
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rework", action="store_true", help="print the rework scan after building")
    ap.add_argument("--no-build", action="store_true", help="scan the existing ledger only")
    args = ap.parse_args(argv)
    if not args.no_build:
        counts = build()
        for title, n in counts.items():
            print(f"{n:>6}  {title}")
        print(f"{sum(counts.values()):>6}  total")
    if args.rework:
        for f in rework_scan(parse_ledger(), hermes_tasks()):
            print("REWORK?", f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
