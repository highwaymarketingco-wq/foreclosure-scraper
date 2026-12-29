#!/usr/bin/env python3
"""Per-county statement of which code-enforcement, county condition and sales data the board holds
(rules 68 and 93). Reads board.db read-only and streamed; writes counts and county names only.

An empty cell is written as "source named in register, not on board" or "none found" with what was
searched. It does not mean the county publishes nothing. --portals also runs one public catalog
search (arcgis.com) for code-enforcement layers inside NC/SC and lists them by county as candidates
to read; they are not verified.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.validation import NC_COUNTIES, SC_COUNTIES, normalize_county  # noqa: E402

LAYERS = ("code", "condition", "sales")
CODE_KEYS = ("code_enforcement", "charlotte_code_enforcement", "lincoln_code", "wake_code_case", "condemned",
             "condemned_signal", "blight_survey")
CODE_SOURCE = re.compile(r"code_(enforcement|violation|case|housing|exterior|demolition|vacant)|condemn|blight|min_housing|nuisance")
REGISTER_TERMS = {
    "code": re.compile(r"code_|condemn|blight|min_housing|nuisance", re.I),
    "condition": re.compile(r"cama|condemn|qpublic", re.I),
    "sales": re.compile(r"_rod|deed|cama|register", re.I),
}


def _has(d, *keys):
    return isinstance(d, dict) and any(d.get(k) not in (None, "", [], {}) for k in keys)


#: a condition, CDU or grade column in the county's own parcel attributes (not air conditioning or condo)
ATTR_CONDITION = re.compile(r"condition|cdu|grade", re.I)


def _attr_condition(attrs) -> bool:
    return isinstance(attrs, dict) and any(
        ATTR_CONDITION.search(k) and not re.search(r"air|upgrade", k, re.I) and v not in (None, "", 0, "0")
        for k, v in attrs.items())


def evidence(rec: dict) -> set[str]:
    """Which layers one board record is evidence for."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    out = set()
    if any(raw.get(k) for k in CODE_KEYS) or CODE_SOURCE.search(str(rec.get("source") or "")):
        out.add("code")
    # a county's own condition grade, never a vision model's and never year built alone
    if (_has(raw.get("condition_cama"), "condition", "condition_code", "grade")
            or _attr_condition(raw.get("gis_attrs_full"))
            or _has(raw.get("cama"), "condition_code", "grade") or _has(raw.get("cama_specs"), "condition")
            or raw.get("condemned_signal")):
        out.add("condition")
    # this property's own transfer, not the nearby comps (recorded_sales)
    if (_has(raw.get("county_deed_ref"), "date") or _has(raw.get("deed_chain"), "transfers")
            or _has(raw.get("last_sale"), "date") or _has(raw.get("cama"), "last_sale_date")
            or _has(raw.get("cama_specs"), "last_sale_date") or _has(raw.get("county_sales"), "sales")
            or _has(raw.get("sc_county_sale"), "sales") or _has(raw.get("transylvania_vacant"), "sale_date")):
        out.add("sales")
    return out


def measure(db: Path):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    total, hits, points = Counter(), defaultdict(Counter), defaultdict(list)
    for lid, st, county, doc in con.execute("select id,state,county,doc from listings"):
        st = (st or "").upper()
        name = normalize_county(county) if county else None
        if not name or name not in (NC_COUNTIES if st == "NC" else SC_COUNTIES if st == "SC" else ()):
            continue
        key = (st, name)
        total[key] += 1
        rec = json.loads(doc)
        for layer in evidence(rec):
            hits[key][layer] += 1
        if lid % 20 == 0 and rec.get("latitude") and rec.get("longitude"):
            points[key].append((float(rec["latitude"]), float(rec["longitude"])))
    return total, hits, points


def register_slugs(register: Path) -> dict:
    """{(layer, state, county): [slug]} from the built-and-zero-row tables of SOURCE_REGISTER.md."""
    out: dict = defaultdict(list)
    names = {("NC", c) for c in NC_COUNTIES} | {("SC", c) for c in SC_COUNTIES}
    for line in register.read_text().splitlines():
        m = re.match(r"\| `([^`]+)` \|", line)
        if not m:
            continue
        slug = m.group(1)
        for layer, pat in REGISTER_TERMS.items():
            if not pat.search(slug):
                continue
            tokens = slug.lower().replace(".", "_")
            for st, county in names:
                flat = county.lower().replace(" ", "_")
                if re.search(rf"(^|_){flat}(_|$)", tokens) and re.search(rf"_{st.lower()}(_|$)", tokens):
                    out[(layer, st, county)].append(slug)
                elif re.search(rf"\b{county} {st}\b", line):
                    out[(layer, st, county)].append(slug)
    return out


def portal_candidates(points) -> list[tuple[str, str, str]]:
    """(county label, title, url) of public catalog layers whose extent is small and inside NC/SC."""
    q = ('(title:"code enforcement" OR title:"code violations" OR title:condemned OR title:"minimum housing") '
         'AND type:"Feature Service"')
    found, start = [], 1
    while start > 0 and start < 500:
        url = "https://www.arcgis.com/sharing/rest/search?" + urllib.parse.urlencode(
            {"q": q, "bbox": "-84.4,32.0,-75.4,36.6", "num": 100, "start": start, "f": "json"})
        req = urllib.request.Request(url, headers={"User-Agent": "public-records-client"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        for item in data.get("results") or []:
            ext = item.get("extent") or []
            if len(ext) != 2 or not item.get("url"):
                continue
            (w, s), (e, n) = ext
            if not (-84.4 <= w and e <= -75.4 and 32.0 <= s and n <= 36.6 and e - w < 1.6):
                continue
            lat, lon = (s + n) / 2, (w + e) / 2
            near = sorted(((p[0] - lat) ** 2 + (p[1] - lon) ** 2, k) for k, ps in points.items() for p in ps)[:25]
            if not near or near[0][0] > 0.04:
                continue
            st, county = Counter(k for _, k in near).most_common(1)[0][0]
            if re.search(r"code|violation|condemn|housing", item["title"], re.I):
                found.append((f"{county}, {st}", item["title"], item["url"]))
        start = data.get("nextStart") or -1
    return sorted(set(found))


def render(total, hits, reg, portals, today: str) -> str:
    keys = [("NC", c) for c in sorted(NC_COUNTIES)] + [("SC", c) for c in sorted(SC_COUNTIES)]
    lines = [f"# Code, county condition and sales data by county, {today}", "",
             "Written by `scripts/county_layer_statement.py` from board.db (read only). A number is rows carrying "
             "that data; it is not a check that the data is right or complete. \"none found\" means: no board row "
             f"carries it and no county-named source for it is listed in `docs/SOURCE_REGISTER.md` (searched {today}). "
             "It does not mean the county publishes none. Code data is mostly city data, so a filled county can "
             "cover one city only. Demolition permits are not counted as code enforcement.", "",
             "| Layer | Counties with data | Source named, not on board | None found |", "|---|---|---|---|"]
    cells, tally = {}, defaultdict(Counter)
    for k in keys:
        for layer in LAYERS:
            n = hits.get(k, {}).get(layer, 0)
            if n:
                cells[k, layer], kind = f"{n:,}", "data"
            elif reg.get((layer, *k)):
                cells[k, layer], kind = "source named: " + ", ".join(sorted(set(reg[layer, k[0], k[1]]))[:3]), "named"
            else:
                cells[k, layer], kind = "none found", "none"
            tally[layer][kind] += 1
    for layer in LAYERS:
        t = tally[layer]
        lines.append(f"| {layer} | {t['data']} of {len(keys)} | {t['named']} | {t['none']} |")
    lines += ["", "| County | Rows | Code enforcement | County condition | Sales or deed date |", "|---|---|---|---|---|"]
    for st, c in keys:
        lines.append(f"| {c}, {st} | {total.get((st, c), 0):,} | " + " | ".join(cells[(st, c), l] for l in LAYERS) + " |")
    if portals is not None:
        lines += ["", f"## Open catalog layers to read (arcgis.com search, {today})", "",
                  "Candidates only: not opened or verified. A layer may hold zones or forms rather than cases. "
                  "County is placed from the layer's extent.", "",
                  "| County | Code data on board | Layer | URL |", "|---|---|---|---|"]
        for label, title, url in portals:
            c, st = label.rsplit(", ", 1)
            have = "yes" if hits.get((st, c), {}).get("code") else "no"
            lines.append(f"| {label} | {have} | {title.replace('|', '/')} | {url.replace(' ', '%20')} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=Path(os.environ.get("BOARD_DB") or ROOT / "board.db"))
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "handoff" / "county_layer_coverage.md")
    ap.add_argument("--portals", action="store_true")
    a = ap.parse_args(argv)
    total, hits, points = measure(a.db)
    portals = portal_candidates(points) if a.portals else None
    a.out.write_text(render(total, hits, register_slugs(ROOT / "docs" / "SOURCE_REGISTER.md"), portals,
                            date.today().isoformat()))
    print(a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
