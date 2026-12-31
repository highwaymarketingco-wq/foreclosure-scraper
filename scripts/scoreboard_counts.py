#!/usr/bin/env python3
"""Counts for docs/handoff/scoreboard_to_0124.md, streamed from board.db (mode=ro).

A count shows a field is filled, not that it is correct. HW = HOT or WARM.

    python scripts/scoreboard_counts.py [--db /path/board.db] [--json FILE]
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.distress_score import unscored_category  # noqa: E402



NOW = datetime.utcnow().isoformat()[:19]


def verdicts(raw: dict, signal: str) -> list[dict]:
    return [e for e in raw.get("verification") or [] if isinstance(e, dict) and e.get("signal") == signal]


def count(r: dict, C: Counter) -> None:
    raw = r.get("raw") or {}
    st, cty, lt = r.get("state"), (r.get("county") or "").strip(), r.get("listing_type")
    ds = raw.get("distress_stack") or {}
    tier = ds.get("tier")
    hw = tier in ("HOT", "WARM")
    calc = raw.get("calc") or {}
    sigs = [str(s) for s in ds.get("signals") or []]
    C["rows"] += 1
    C[f"tier {tier}"] += 1

    cat = unscored_category(SimpleNamespace(raw=raw, listing_type=lt, source=r.get("source")))
    if cat and (ds.get("score") or 0) > 0:
        C["R2 unscored-category rows still scored"] += 1
        C["R2 of which HW"] += hw
    lanes = raw.get("lane_scores") or {}
    if cat and any((lanes.get(k) or {}).get("shortlist") for k in ("dpa", "foreclosure")):
        C["R2 unscored-category rows on a shortlist"] += 1
    if st == "NC" and cty == "Mecklenburg":
        for e in verdicts(raw, "tax_lien"):
            C[f"R7 Mecklenburg tax verdict {e.get('verdict')}"] += 1
    if st == "SC" and cty in ("Greenville", "Greenwood"):
        for e in verdicts(raw, "tax_lien"):
            C[f"R6 {cty} tax verdict {e.get('verdict')}"] += 1
    if ds.get("equity_evidenced") and calc.get("as_is_value") is None:
        C["R12 equity evidenced without as-is value"] += 1
        C[f"R12 tier {tier}"] += 1
    if not cty:
        C["R43 rows with no county"] += 1
    elif re.search(r"(?i)\bcounty$|statewide", cty):
        C["R43 county spelled with 'County'/'Statewide'"] += 1
    else:
        C["R33 rows with county but no county size"] += not raw.get("county_size")
    sc_stage = raw.get("sc_tax_stage") or {}
    if sc_stage:
        C["R39 SC rows with a tax stage"] += 1
        C[f"R39 stage as of {str(sc_stage.get('as_of'))[:10]}"] += 1
    if raw.get("landed_by") and str(r.get("first_seen"))[:10] >= "2026-12-30":
        C["R40 landed since 12/30"] += 1
        C["R40 of which no enrich stamp"] += not raw.get("landed_enrich")
    if raw.get("sqft_source") == "comp_backfill":
        rec = raw.get("comp_backfill") or raw.get("data_backfill")
        C["R42 sqft from a comparable, no matching-address record"] += not rec
        C["R42 of which HW"] += bool(hw and not rec)
    if raw.get("nc_tax_lien_ad") or raw.get("albemarle_observer_tax_list"):
        C["R47 newspaper tax-list rows"] += 1
        C[f"R47 county {cty}"] += 1
    if st == "SC" and raw.get("entity_type") == "entity":
        done = raw.get("sc_sos_entity") or raw.get("sos_screen") or raw.get("sos_agent")
        C["R27 SC company rows"] += 1
        C["R27 without SoS result"] += not done
        C["R27 without SoS result, HW"] += bool(hw and not done)
    inc = raw.get("incarceration") or {}
    if inc:
        kind = inc.get("facility_type") or "county or unstated"
        C[f"R35 {kind} match"] += 1
        C[f"R35 {kind} match, no release date"] += not (
            inc.get("release_date") or inc.get("projected_release_date") or inc.get("scheduled_release_date"))
    ph = raw.get("payment_history") or {}
    if ph:
        C["R28 rows with payment history"] += 1
        C["R28 with a paid date"] += bool(ph.get("last_payment_date"))
        C["R28 with a payment plan answer"] += ph.get("payment_plan") not in (None, "not_published", "unknown")
        C["R28 with taxing units"] += bool(ph.get("taxing_units"))
    for m, s in (("Hampton", "SC"), ("Chester", "SC"), ("Lenoir", "NC")):
        if st == s and cty == m and not (raw.get("owner_mailing") or {}).get("mailing"):
            C[f"R31 {m} rows without mailing"] += 1

    if not hw:
        return
    C["HW"] += 1
    C[f"R32 HW {st} {cty}"] += 1
    if any("tax" in s for s in sigs) or lt in ("tax_lien", "tax_sale"):
        C["R17 HW tax leads"] += 1
        v = [str(e.get("verdict")) for e in verdicts(raw, "tax_lien")]
        e = (verdicts(raw, "tax_lien") or [{}])[-1]
        expired = bool(e.get("expires_at")) and str(e["expires_at"])[:19] < NOW
        C["R17 " + ((v[-1] + (" (expired)" if expired else "")) if v else "never checked")] += 1
    if cty == "Mecklenburg" and any("code" in s for s in sigs):
        C["R18 Charlotte-area code rows scored"] += 1
        v = [str(e.get("verdict")) for e in verdicts(raw, "code_enforcement")]
        C["R18 " + (v[-1] if v else "never checked")] += 1
    if st == "NC" and not raw.get("owner_phone") and not raw.get("phone_search"):
        C["R22 NC HW with neither phone nor 'no free match'"] += 1
    C[f"R14 road {(raw.get('road_access') or {}).get('access')}"] += 1
    C[f"R23 mortgage {(raw.get('open_mortgage') or {}).get('state')}"] += 1
    C[f"R23 liens {(raw.get('lien_screen') or {}).get('state')}"] += 1
    C["R23 memorandum recorded"] += bool(raw.get("memorandum"))
    C[f"R24 deed out {(raw.get('deed_out') or {}).get('status')}"] += 1
    street = str(r.get("street_address") or "")
    if not re.match(r"\s*\d", street):
        why = ((raw.get("location_fill") or {}).get("unknown") or {}).get("street")
        C["R25 no house number, reason written" if why else "R25 no house number, no reason"] += 1
    C["R26 no owner name"] += not r.get("owner_name")
    C["R26 no owner record"] += not raw.get("owner_record")
    vs = raw.get("value_split") or {}
    C["R29 neither land nor building value"] += vs.get("land_value") is None and vs.get("building_value") is None
    C["R33 no code-problem block"] += not raw.get("code_problems")
    rehab = any(calc.get(k) for k in ("rehab_low", "rehab_expected", "rehab_high"))
    if rehab:
        basis = str(calc.get("rehab_basis") or "")
        C["R41 HW with a rehab figure"] += 1
        C["R41 of which " + (basis.split(":")[0] or "no basis")] += 1
    C["R44 no map location"] += r.get("latitude") is None
    C["R44 no ZIP"] += not r.get("zip_code")
    C["R44 no city"] += not r.get("city")
    if not raw.get("flood_zone"):
        C["R45 no flood zone"] += 1
        C["R45 of which has a map location"] += r.get("latitude") is not None
    if str(r.get("property_kind") or "unknown") == "unknown":
        C["R46 kind unknown"] += 1
        le = (raw.get("landed_enrich") or {}).get("kind")
        C["R46 unknown with no basis or reason"] += not (raw.get("property_kind_basis") or le)
    C["R48 no last sale and no tenure"] += not (raw.get("last_sale") or raw.get("tenure") or (raw.get("gis") or {}).get("last_sale"))
    C["R48 no year built"] += not r.get("year_built")
    flags = (raw.get("data_quality") or {}).get("flags") or []
    dup = [f for f in list(flags) + list(raw.get("qa_flags") or []) if "dup_address" in str(f) or "duplicate" in str(f)]
    if dup and calc.get("arv_expected") is not None:
        held = raw.get("value_hold") or raw.get("valuation_hold") or raw.get("value_fix") or calc.get("arv_withheld")
        C["R50 HW duplicate-address rows with an ARV and no hold"] += not held


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(ROOT / "board.db"))
    ap.add_argument("--json")
    a = ap.parse_args()
    C: Counter = Counter()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60)
    for (doc,) in con.execute("select doc from listings"):
        count(json.loads(doc), C)
    for k in sorted(C):
        if not k.startswith("R32 HW"):
            print(f"{C[k]:>10,}  {k}")
    for k, v in sorted(((k, v) for k, v in C.items() if k.startswith("R32 HW")), key=lambda x: x[1])[:12]:
        print(f"{v:>10,}  {k}")
    seen = {k[len("R32 HW "):] for k in C if k.startswith("R32 HW")}
    print("counted at", datetime.now().isoformat(timespec="minutes"))
    if a.json:
        Path(a.json).write_text(json.dumps({"counts": dict(C), "hw_counties": sorted(seen)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
