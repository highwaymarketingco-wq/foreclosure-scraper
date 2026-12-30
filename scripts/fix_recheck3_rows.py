#!/usr/bin/env python3
"""Fix what the third HOT recheck (2026-12-29) found, from the county layers
(scripts/pull_county_records.py).

  sheds    Rutherford: no heated area and the whole building value is outbuildings, so the house
           on the row goes. Held where the row has bedrooms, bathrooms or a year built, an assessor
           card with beds and baths, or the county classes the parcel commercial or mobile home.
  sqft     Rutherford: the county's heated area replaces a house size more than 5% off it.
  houses   a row labelled land whose county record shows a single-family dwelling is one.
  debt     an heir row's stored stack loses recorded_debt where the row holds no debt figure.
  mailing  the stored owner mailing follows the county's current one, only where the county owner
           shares a surname with the row's owner (otherwise the parcel may have sold). A "C/O name"
           line is never dropped: such a mailing is left as it is, and counted as held where
           the address behind it differs.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
--ids-out lists changed rows for scripts/recompute_valuation_streaming.py --ids-file and
scripts/restamp_after_read_fixes.py --also-ids.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import fix_rutherford_and_hot_rows as batch4  # noqa: E402
from fix_hot_county_check import house_number, num  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.absentee_rule import line_state  # noqa: E402
from foreclosure_scraper.enrichment_owner_mailing import _is_absentee  # noqa: E402

PARTS = ("sheds", "sqft", "houses", "debt", "mailing")
FIELDS = ("living_sqft", "property_kind", "living_sqft_estimated")
HEIR = batch4.HEIR
MAILING_SOURCES = (HEIR, *batch4.ROLL_ROWS)
WORDS = {"TRAIL": "TRL", "ROAD": "RD", "STREET": "ST", "DRIVE": "DR", "LANE": "LN", "AVENUE": "AVE",
         "HIGHWAY": "HWY", "CIRCLE": "CIR", "COURT": "CT", "PLACE": "PL", "BOULEVARD": "BLVD",
         "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W"}


CARE_OF = re.compile(r"(?:\bC\s*/\s*O\b|\bATTN\b:?|%)[^,\d]*?(?:,|(?=\bP\.?\s*O\.?\s+BOX\b)|(?=\d))", re.I)
NAME_TAILS = frozenset("HEIRS HEIR ESTATE THE OF ET AL ETAL AND JR SR II III IV".split())


def surnames(name) -> set:
    """Surname words of each owner in a county name line: the part before the comma, else (the
    Buncombe and Pickens rolls write both orders, with no comma) the first and last word."""
    out: set = set()
    for seg in re.split(r"[;&]", str(name or "").upper()):
        head, comma, _ = seg.partition(",")
        words = [w for w in re.findall(r"[A-Z]+", head) if len(w) > 1 and w not in NAME_TAILS]
        if words:
            out |= set(words) if comma else {words[0], words[-1]}
    return out


def digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def norm(v) -> str:
    return " ".join(WORDS.get(t, t) for t in re.findall(r"[A-Z0-9]+", str(v or "").upper()))


def index(records: dict) -> dict:
    """{(county, parcel key): [county records]}."""
    out: dict = defaultdict(list)
    for a in records.get("Rutherford", ()):
        out[("Rutherford", digits(a.get("PIN")))].append(a)
    for a in records.get("Buncombe", ()):
        out[("Buncombe", digits(a.get("pin"))[:10])].append(a)
    for a in records.get("Pickens", ()):
        out[("Pickens", str(a.get("PIN") or "").strip())].append(a)
    out.pop(("Rutherford", ""), None)
    return out


def records_for(row: dict, county: dict) -> list:
    name, pid = row.get("county"), str(row.get("parcel_id") or "").strip()
    if name == "Rutherford":
        key = digits(pid)
        return county.get((name, key), []) if len(key) == 10 else []
    if name == "Buncombe":
        return county.get((name, digits(pid)[:10]), [])
    return county.get((name, pid), []) if name == "Pickens" else []


def county_owner(a: dict) -> str:
    return str(a.get("Property_Owner") or a.get("owner") or ";".join(filter(None, (a.get("NAME1"), a.get("NAME2")))) or "")


def county_mailing(a: dict) -> tuple[str, str, str, str]:
    """(street, city, state, zip)."""
    if "Owner_Mailing_Address_1" in a:
        parts = (a.get("Owner_Mailing_Address_1"), a.get("Owner_Mailing_Address_2"))
        rest = (a.get("Owner_Mailing_Address_City"), a.get("Owner_Mailing_Address_State"), a.get("Owner_Mailing_Address_Zip"))
    elif "Address" in a:
        parts, rest = (a.get("Address"),), (a.get("CityName"), a.get("State"), a.get("Zipcode"))
    else:
        parts, rest = (a.get("ADD1"),), (a.get("CITY"), a.get("STATE"), a.get("ZIP"))
    street = " ".join(str(p).strip() for p in parts if str(p or "").strip())
    city, state, zip_code = (str(v or "").strip() for v in rest)
    return " ".join(street.split()), city, state, zip_code[:5]


def one(records: list, key: str) -> float | None:
    """The figure of a parcel with one county record (or records that agree), else None."""
    values = {num(a.get(key)) for a in records}
    return values.pop() if len(values) == 1 else None


def same_parcel_address(row: dict, records: list) -> bool:
    """False where the row has a house number and the county's parcel does not carry it."""
    mine = house_number(row.get("street_address"))
    return not mine or any(house_number(a.get("Physical_Address")) == mine for a in records)


def fix_sheds(row: dict, raw: dict, records: list, held: Counter) -> str:
    if row.get("county") != "Rutherford" or row.get("property_kind") not in batch4.HOUSE_KINDS or not records:
        return ""
    heated, building, out = (one(records, k) for k in
                             ("Heated_Area", "Total_Building_Value_Assessed", "Total_Outbuilding_Value"))
    if heated is None or building is None or out is None or heated > 0 or building - out > 0:
        return ""
    card = raw.get("assessor_card_check") if isinstance(raw.get("assessor_card_check"), dict) else {}
    if num(row.get("bedrooms")) or num(row.get("bathrooms")) or num(row.get("year_built")) or card.get("beds_baths"):
        held["sheds: the row has beds, baths or a year built"] += 1
        return ""
    if any(re.search(r"COMMERCIAL|MOBILE", str(a.get("Land_Class") or ""), re.I) for a in records):
        held["sheds: county class is commercial or mobile home"] += 1
        return ""
    foot = raw.get("footprint") if isinstance(raw.get("footprint"), dict) else {}
    if not (foot.get("estimated") or row.get("source") == HEIR or not num(row.get("living_sqft"))):
        held["sheds: a house size from another record"] += 1
        return ""
    if not same_parcel_address(row, records):
        held["sheds: house number is not on this county parcel"] += 1
        return ""
    row["living_sqft"], row["property_kind"] = None, "land"
    raw["vacant_per_county"] = {"basis": "no heated area; outbuildings only", "at": date.today().isoformat()}
    return "sheds: house removed"


def fix_sqft(row: dict, raw: dict, records: list, held: Counter) -> str:
    if row.get("county") != "Rutherford" or row.get("property_kind") not in batch4.HOUSE_KINDS or not records:
        return ""
    heated, mine = one(records, "Heated_Area"), num(row.get("living_sqft"))
    if not heated or not mine or abs(mine - heated) / heated <= 0.05:
        return ""
    if not same_parcel_address(row, records):
        held["sqft: house number is not on this county parcel"] += 1
        return ""
    row["living_sqft"], row["living_sqft_estimated"] = heated, False
    return "sqft: county heated area"


def fix_houses(row: dict, raw: dict, records: list) -> str:
    if row.get("property_kind") != "land" or not records:
        return ""
    heated = None
    if row.get("county") == "Buncombe":
        dwelling = all(str(a.get("Class")).strip() == "100" and num(a.get("BuildingValue")) > 0 for a in records)
    elif row.get("county") == "Rutherford":
        heated = one(records, "Heated_Area")
        dwelling = bool(heated) and all("SINGLE FAMILY" in str(a.get("Land_Class") or "").upper() for a in records) \
            and same_parcel_address(row, records)
    else:
        return ""
    if not dwelling:
        return ""
    row["property_kind"] = "single_family"
    if heated:
        row["living_sqft"], row["living_sqft_estimated"] = heated, False
    for k in ("vacant_lot", "vacant_per_county"):
        raw.pop(k, None)
    return "houses: the county shows a dwelling"


def fix_debt(row: dict, raw: dict) -> str:
    ds = raw.get("distress_stack")
    if row.get("source") != HEIR or not isinstance(ds, dict) or "recorded_debt" not in (ds.get("signals") or []):
        return ""
    if raw.get("amount_owed") or num((raw.get("tax_owed") or {}).get("balance")) \
            or num(row.get("judgment_amount")) or num(row.get("opening_bid")):
        return ""
    keep = [s for s in ds["signals"] if s != "recorded_debt"]
    left = {batch4.SIGNAL_CATEGORY.get(s) for s in keep}
    cats = [c for c in ds.get("categories") or [] if c in left]
    raw["distress_stack"] = dict(ds, signals=keep, categories=cats, stack=min(int(ds.get("stack") or 0), len(cats)))
    return "debt: signal with no figure taken off"


def fix_mailing(row: dict, raw: dict, records: list, held: Counter) -> str:
    om = raw.get("owner_mailing")
    if not isinstance(om, dict) or not om.get("mailing") or not records:
        return ""
    if not (row.get("source") == HEIR or (row.get("county") == "Rutherford" and row.get("source") in MAILING_SOURCES)):
        return ""
    found = {county_mailing(a) for a in records}
    if len(found) != 1:
        held["mailing: the parcel has several mailings"] += 1
        return ""
    street, city, state, zip_code = found.pop()
    if not street or not city:
        return ""
    old_line = str(om["mailing"])
    have = norm(CARE_OF.sub(" ", old_line))
    if have == norm(f"{street} {city}") or have.startswith(norm(f"{street} {city}") + " "):
        return ""
    if re.search(r"\bC\s*/\s*O\b|\bATTN\b|%", old_line, re.I):
        held["mailing: a C/O line and a different address"] += 1
        return ""
    theirs = set().union(*(surnames(county_owner(a)) for a in records))
    if not surnames(row.get("owner_name")) & theirs:
        held["mailing: county owner shares no surname (possibly sold)"] += 1
        return ""
    line = " ".join(filter(None, (street, city, state, zip_code))).upper()
    new = {k: v for k, v in om.items() if k not in ("mail_state", "out_of_state", "absentee", "absentee_reason",
                                                    "absentee_restamped", "city", "state", "zip", "street")}
    situs = row.get("street_address")
    new.update(mailing=line, source="county_layer", as_of=date.today().isoformat(),
               absentee=_is_absentee(situs, line, row.get("city"), row.get("zip_code"), row.get("state")))
    st = line_state(line, row.get("state"), street)
    if st:
        new["mail_state"], new["out_of_state"] = st, st != str(row.get("state") or "").upper()
    raw["owner_mailing"] = new
    outreach = raw.get("outreach")
    if isinstance(outreach, dict) and outreach.get("mailing_address"):
        raw["outreach"] = dict(outreach, mailing_address=line)
    return "mailing: county's current address"


def change_for(row: dict, parts: set, county: dict, held: Counter) -> tuple[dict, dict, list]:
    old = copy.deepcopy(row)
    raw = row["raw"] = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    records = records_for(row, county)
    why = []
    if "sheds" in parts:
        why.append(fix_sheds(row, raw, records, held))
    if "sqft" in parts:
        why.append(fix_sqft(row, raw, records, held))
    if "houses" in parts:
        why.append(fix_houses(row, raw, records))
    if "debt" in parts:
        why.append(fix_debt(row, raw))
    if "mailing" in parts:
        why.append(fix_mailing(row, raw, records, held))
    old_raw = old.get("raw") or {}
    patch = {f: row.get(f) for f in FIELDS if row.get(f) != old.get(f)}
    undo = {f: old.get(f) for f in patch}
    keys = [k for k in set(raw) | set(old_raw) if raw.get(k) != old_raw.get(k)]
    if keys:
        patch["raw"] = {k: raw[k] if k in raw else board_db.DELETE_RAW_FIELD for k in keys}
        undo["raw"] = {k: old_raw.get(k) for k in keys}
    return patch, undo, [w for w in why if w]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--only", default=",".join(PARTS))
    ap.add_argument("--records", default=str(REPO / "data" / "plans" / "county_records_recheck3_2026-12-29.json"))
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            old = dict(u["old"])
            if "raw" in old:
                old["raw"] = {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in old["raw"].items()}
            patches[u["id"]] = dict(old, _expect_key=u["key"])
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {batch4.write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0
    parts = {p.strip() for p in args.only.split(",") if p.strip()}
    county = index(json.loads(Path(args.records).read_text()))
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    c, held, patches, undo = Counter(), Counter(), {}, []
    q = "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE county IN ('Rutherford','Buncombe','Pickens')"
    for lid, key, doc, refs in conn.execute(q):
        row = shared.inflate(json.loads(doc), refs)
        patch, old, why = change_for(row, parts, county, held)
        if not patch:
            continue
        c.update(why)
        patches[lid] = dict(patch, _expect_key=key)
        undo.append({"id": lid, "key": key, "old": old})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    for k in sorted(held):
        print(f"  held, {k}: {held[k]:,}")
    print(f"rows to write: {len(patches):,}")
    if args.ids_out:
        Path(args.ids_out + ".json").write_text(json.dumps(sorted(patches)))
        Path(args.ids_out + ".txt").write_text("".join(f"{i}\n" for i in sorted(patches)))
    return batch4.finish(patches, undo, args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
