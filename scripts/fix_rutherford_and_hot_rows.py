#!/usr/bin/env python3
"""Fix what the second HOT recheck (2026-12-29) found.

  roll     Rutherford county-tax figures follow the county's complete unpaid real-estate roll, by
           county account: the all-years total, or no figure and no debt signal when there is no
           bill (rutherford_roll.py).
  names    Rutherford heir rows naming a person the county layer no longer lists take the layer's
           owner, only where a surname is shared (no shared surname may be a sale: left alone).
  phantom  Buncombe and Rutherford: county building value 0, so the house on the row goes.
  unsourced  heir rows with a `judgment` amount nothing on the row states lose it.
  pickens  the balance follows the county's current delinquent list (amount_due).
  road     Transylvania road text with no house number is marked road-only.
  twins    a Rutherford roll row on the same parcel as an heir row is marked duplicate_of it
           (kept, unscored: the database route cannot delete rows).

Heir rows are left out of scoring passes (owner 2026-12-24), so where a debt goes its signal is
taken off their stored distress_stack here; the tier is not changed.

Inputs: --roll (the unpaid-bill jsonl), --parcels (county layer pull: Parcel_Number, PIN, owner,
building value), --buncombe ({pin: [BuildingValue]}). Dry run by default. --apply writes by row id
with an undo file; --undo FILE [--apply] restores. --ids-out lists changed rows for, in order:
  scripts/recompute_valuation_streaming.py --ids-file IDS.txt --apply
  scripts/score_board_streaming.py --only-ids IDS.json --by-id --refresh-equity --apply
  scripts/fix_hot_county_check.py --refresh-equity IDS.json --apply
"""
from __future__ import annotations

import argparse
import copy
import html
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from fix_hot_county_check import house_number, num  # noqa: E402
from foreclosure_scraper import board_db, parcel_cache, rutherford_roll  # noqa: E402
from foreclosure_scraper.distress_score import SIGNAL_CATEGORY  # noqa: E402
from foreclosure_scraper.enrichment_amount_owed import _tax_owed_promotion  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import _GENERIC_KEYS  # noqa: E402
from foreclosure_scraper.tax_binding import amount_only_total  # noqa: E402
from foreclosure_scraper.verification.core import records_of  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
#: rows a review found must not be written yet (the roll read has a gap in tax year 2025; some
#: county amounts are doubled). Read by default so a forgotten flag cannot erase a real debt.
HOLD_FILES = (REPO / "data" / "plans" / "rutherford_hold_ids_2026-12-29.txt",
              REPO / "data" / "plans" / "hold_batch4_rest_2026-12-29.json")
#: what a hidden twin hands to the heir row that stays, where that row has none
CARRY_CONTACT = ("owner_phone", "dnc_scrub", "skip_trace", "payment_history")
CARRY_TAX = ("tax_owed", "amount_owed")
PARTS = ("roll", "names", "phantom", "unsourced", "pickens", "road", "twins")
FIELDS = ("judgment_amount", "owner_name", "living_sqft", "property_kind")
HEIR = "counties_nc.nc_heir_estate_parcels"
ROLL_ROWS = ("counties_nc.rutherford_tax", "counties_nc.rutherford_wildfire_tax")
HOUSE_KINDS = ("single_family", "townhouse", "multi_family")     # a mobile home is taxed apart
NAME_NOISE = frozenset("HEIRS HEIR ESTATE THE OF ET AL ETAL AND".split())
SUFFIXES = frozenset("JR SR II III IV".split())


def same_person(a: list, b: list) -> bool:
    """Surname and first given name of `a` are in `b`, and no conflicting JR / SR."""
    sa, sb = SUFFIXES & set(a), SUFFIXES & set(b)
    return set([t for t in a if t not in SUFFIXES][:2]) <= set(b) and not (sa and sb and sa != sb)


def digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


class Roll:
    """The county layer and its unpaid bills, keyed by parcel id."""

    def __init__(self, parcels: list, bills_path: Path, read: str):
        self.read = read
        self.by_pin: dict[str, set] = defaultdict(set)
        self.account: dict[str, dict] = {}
        for a in parcels:
            n, p = str(a.get("Parcel_Number") or "").strip(), digits(a.get("PIN"))
            if not n:
                continue
            self.account[n] = a
            if len(p) == 10:
                self.by_pin[p].add(n)
        self.bills: dict[str, dict] = defaultdict(dict)
        with open(bills_path) as fh:
            for line in fh:
                d = json.loads(line)
                if str(d.get("AbstractType") or "").upper() != "REI":
                    continue
                self.bills[str(d.get("ParcelNumber"))][d.get("Bill") or d.get("IDHash")] = d

    def accounts(self, row: dict) -> tuple[list, str]:
        """(county accounts of this row, "") or ([], why it is not decided)."""
        pid = str(row.get("parcel_id") or "").strip()
        raw = row["raw"]
        own = {str((raw.get(k) or {}).get("parcel") or "").strip()
               for k in ("rutherford_tax", "rutherford_wildfire")} - {""}
        found = self.by_pin.get(pid) or ({pid} if pid in self.account else set())
        if not found:
            found = own & set(self.account)
        if not found:
            return [], "parcel not on the county layer"
        if own & found:
            return sorted(own & found), ""
        if own and row.get("source") in ROLL_ROWS:
            return [], "the row's account is not on its parcel"
        if len(found) > 1 and len({str(self.account[n].get("Property_Owner")) for n in found}) > 1:
            return [], "several accounts and owners on one parcel"
        return sorted(found), ""

    def marker(self, accounts: list) -> dict:
        by_year: dict[str, float] = defaultdict(float)
        for n in accounts:
            for d in self.bills.get(n, {}).values():
                due = num((d.get("Values") or {}).get("AmountDue"))
                if due > 0:
                    by_year[str(d.get("BillYear"))] += due
        return {"read": self.read, "account": accounts[0] if len(accounts) == 1 else None,
                "accounts": accounts, "by_year": {y: round(v, 2) for y, v in sorted(by_year.items())}}


def checked_since(raw: dict, read: str) -> bool:
    return any(r.get("signal") == "tax_lien" and r.get("verdict") == "confirmed"
               and str(r.get("checked_at") or "")[:10] > read for r in records_of(raw))


def fix_roll(row: dict, raw: dict, roll: Roll | None, held: Counter) -> str:
    if roll is None or row.get("county") != "Rutherford" or row.get("source") not in rutherford_roll.SOURCES:
        return ""
    if not (raw.get("tax_owed") or raw.get("rutherford_tax") or raw.get("rutherford_wildfire")
            or num(row.get("judgment_amount"))):
        return ""
    if checked_since(raw, roll.read):
        held["roll: confirmed by a newer county check"] += 1
        return ""
    accounts, why = roll.accounts(row)
    if not accounts:
        held[f"roll: {why}"] += 1
        return ""
    before = (num(row.get("judgment_amount")), num((raw.get("tax_owed") or {}).get("balance")))
    raw[rutherford_roll.KEY] = m = roll.marker(accounts)
    rutherford_roll.apply(row)
    total = sum(m["by_year"].values())
    if not total:
        return "roll: no unpaid bill, figure removed"
    was = max(before)
    how = "unchanged" if abs(was - total) < 1 else "raised" if total > was else "lowered"
    return f"roll: all-years total ({how})"


def people(name) -> list:
    """[[surname, given, ...]] per owner of a county name line."""
    out = []
    for seg in re.split(r"[;&]", html.unescape(str(name or "")).upper()):
        toks = [t for t in re.findall(r"[A-Z]+", seg) if len(t) > 1 and t not in NAME_NOISE]
        if toks:
            out.append(toks)
    return out


def fix_names(row: dict, raw: dict, roll: Roll | None, held: Counter) -> str:
    if roll is None or row.get("county") != "Rutherford" or row.get("source") != HEIR:
        return ""
    accounts = roll.by_pin.get(str(row.get("parcel_id") or "").strip()) or set()
    county = ";".join(sorted({str(roll.account[n].get("Property_Owner") or "").strip() for n in accounts} - {""}))
    mine, theirs = people(row.get("owner_name")), people(county)
    if not mine or not theirs:
        return ""
    if all(any(same_person(p, q) for q in theirs) for p in mine):
        return ""
    have = {t for p in theirs for t in p}
    if not any(p[0] in have for p in mine):
        held["names: no shared surname (possibly sold)"] += 1
        return ""
    row["owner_name"] = county
    for k in ("owner_phone", "name_check"):          # both were matched to the old name
        raw.pop(k, None)
    return "names: the county's current owner"


def fix_phantom(row: dict, raw: dict, roll: Roll | None, buncombe: dict, held: Counter) -> str:
    if row.get("property_kind") not in HOUSE_KINDS or not num(row.get("living_sqft")):
        return ""
    pid = str(row.get("parcel_id") or "").strip()
    if row.get("county") == "Buncombe":
        values = buncombe.get(digits(pid)[:10]) or []
    elif row.get("county") == "Rutherford" and roll is not None:
        values = [roll.account[n].get("Total_Building_Value_Assessed") for n in roll.by_pin.get(pid) or ()]
    else:
        return ""
    if not values or any(v is None or str(v).strip() == "" or num(v) > 0 for v in values):
        return ""
    card = raw.get("assessor_card_check") if isinstance(raw.get("assessor_card_check"), dict) else {}
    if num(row.get("bedrooms")) or num(row.get("bathrooms")) or num(row.get("year_built")) or card.get("beds_baths"):
        held["phantom: the row has beds, baths or a year built"] += 1
        return ""
    foot = raw.get("footprint") if isinstance(raw.get("footprint"), dict) else {}
    estimate = bool(foot.get("estimated")) and abs(num(foot.get("est_living_sqft")) - num(row["living_sqft"])) < 1
    if not (estimate or row.get("source") == HEIR):
        held["phantom: a house size from another record"] += 1
        return ""
    if house_number(row.get("street_address")):
        held["phantom: the row has a house number (house may be on another parcel)"] += 1
        return ""
    row["living_sqft"], row["property_kind"] = None, "land"
    raw["vacant_per_county"] = {"basis": "county building value 0", "at": date.today().isoformat()}
    return "phantom: house removed"


def fix_unsourced(row: dict, raw: dict) -> str:
    ao = raw.get("amount_owed")
    if row.get("source") != HEIR or raw.get("tax_owed") or not isinstance(ao, dict) or ao.get("source") != "judgment":
        return ""
    value = num(ao.get("value"))
    if not value or abs(num(row.get("judgment_amount")) - value) > 0.01:
        return ""
    for name, blk in raw.items():
        if name != "amount_owed" and isinstance(blk, dict) and any(
                abs(num(blk.get(k)) - value) < 0.01 for k in _GENERIC_KEYS):
            return ""
    raw.pop("amount_owed")
    row["judgment_amount"] = None
    return "unsourced: amount nothing states removed"


def fix_pickens(row: dict, raw: dict) -> str:
    old = raw.get("tax_owed")
    if row.get("county") != "Pickens" or not isinstance(old, dict):
        return ""
    for rec in records_of(raw):
        total = amount_only_total(row, rec)
        if total is None:
            continue
        was = num(old.get("balance"))
        if abs(was - total) < 0.01:
            return ""
        raw["tax_owed"] = dict(old, balance=total, basis="county_site_verified", source="county_site_verified",
                               verifier=rec.get("verifier"), checked_at=rec.get("checked_at"))
        if (raw.get("amount_owed") or {}).get("source") in ("tax_owed", "judgment"):
            new = _tax_owed_promotion(dict(raw, amount_owed=None), row)
            if new:
                raw["amount_owed"] = new
            else:
                raw.pop("amount_owed", None)
        if abs(num(row.get("judgment_amount")) - was) < 0.01:
            row["judgment_amount"] = total
        return "pickens: balance follows the county list"
    return ""


def fix_road(row: dict, raw: dict) -> str:
    street = " ".join(str(row.get("street_address") or "").split())
    if row.get("county") != "Transylvania" or not street or raw.get("situs_road_only") or re.match(r"\d", street):
        return ""
    raw["situs_road_only"] = {"road": street, "reason": "none_published",
                              "note": "the county publishes no house number; never mail or visit this text"}
    return "road: marked road-only"


def strip_signals(row: dict, raw: dict, had_debt: bool, roll_cleared: bool) -> str:
    """Heir rows keep their stored stack: take off the signals whose figure just went."""
    ds = raw.get("distress_stack")
    if row.get("source") != HEIR or not isinstance(ds, dict):
        return ""
    gone = set()
    if had_debt and not raw.get("amount_owed"):
        gone.add("recorded_debt")
    if roll_cleared:
        gone |= {"tax_lien", "tax_sale", "tax_lien_chronic", "recorded_debt"}
    signals = ds.get("signals") or []
    if not gone & set(signals):
        return ""
    keep = [s for s in signals if s not in gone]
    left = {SIGNAL_CATEGORY.get(s) for s in keep}
    cats = [c for c in ds.get("categories") or [] if c in left]
    raw["distress_stack"] = dict(ds, signals=keep, categories=cats, stack=min(int(ds.get("stack") or 0), len(cats)))
    return "signals: debt signal taken off the stored stack (tier unchanged)"


def change_for(row: dict, parts: set, roll: Roll | None, buncombe: dict, held: Counter) -> tuple[dict, dict, list]:
    old = copy.deepcopy(row)
    raw = row["raw"] = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    had_debt = bool(raw.get("amount_owed"))
    why = []
    if "roll" in parts:
        why.append(fix_roll(row, raw, roll, held))
    if "names" in parts:
        why.append(fix_names(row, raw, roll, held))
    if "phantom" in parts:
        why.append(fix_phantom(row, raw, roll, buncombe, held))
    if "unsourced" in parts:
        why.append(fix_unsourced(row, raw))
    if "pickens" in parts:
        why.append(fix_pickens(row, raw))
    if "road" in parts:
        why.append(fix_road(row, raw))
    why.append(strip_signals(row, raw, had_debt and any(w for w in why), rutherford_roll.says_nothing_unpaid(raw)))
    old_raw = old.get("raw") or {}
    patch = {f: row.get(f) for f in FIELDS if row.get(f) != old.get(f)}
    undo = {f: old.get(f) for f in patch}
    keys = [k for k in set(raw) | set(old_raw) if raw.get(k) != old_raw.get(k)]
    if keys:
        patch["raw"] = {k: raw[k] if k in raw else board_db.DELETE_RAW_FIELD for k in keys}
        undo["raw"] = {k: old_raw.get(k) for k in keys}
    return patch, undo, [w for w in why if w]


UNSCORED_STACK = {"tier": "COLD", "stack": 0, "categories": [], "signals": [], "score": 0,
                  "equity_band": None, "absentee": False, "out_of_state": False, "contactable": False,
                  "surviving_senior_debt_risk": False, "unscored_category": "duplicate_row"}


def twin_patches(groups: dict) -> list:
    """[(row id, marker)] for roll rows that repeat an heir row's parcel."""
    out = []
    for rows in groups.values():
        heirs = [r for r in rows if r[1] == HEIR]
        if len(heirs) != 1:
            continue
        hid, _, names, _ = heirs[0]
        surnames = {p[0] for p in names}
        for lid, source, mine, sale in rows:
            if source in ROLL_ROWS and not sale and surnames & {p[0] for p in mine}:
                out.append((lid, {"id": hid, "reason": "same county parcel and owner as the heir row"}))
    return out


def hold_ids(paths) -> set:
    """Row ids from .json lists or one-id-per-line files. A missing file stops the run."""
    out: set = set()
    for p in paths:
        text = Path(p).read_text()
        out |= {int(x) for x in (json.loads(text) if str(p).endswith(".json") else text.split())}
    return out


def carry_over(heir: dict, twin: dict) -> dict:
    """{raw key or "judgment_amount": value} the kept heir row takes from its hidden twin. Contact
    facts only where both rows name the same person; a tax figure only where the heir row has none
    and the county roll has not said there is none."""
    raw, other = heir.get("raw") or {}, twin.get("raw") or {}
    out = {}
    if any(same_person(p, q) for p in people(heir.get("owner_name")) for q in people(twin.get("owner_name"))):
        out = {k: other[k] for k in CARRY_CONTACT if other.get(k) and not raw.get(k)}
        if raw.get("owner_phone"):
            out.pop("dnc_scrub", None)
    if other.get("tax_owed") and not raw.get("tax_owed") and not rutherford_roll.says_nothing_unpaid(raw):
        out.update({k: other[k] for k in CARRY_TAX if other.get(k)})
        if num(twin.get("judgment_amount")) and not num(heir.get("judgment_amount")):
            out["judgment_amount"] = twin["judgment_amount"]
    return out


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 2000):
        chunk = dict(items[i:i + 2000])
        with board_lock(REPO, owner="fix_rutherford_and_hot_rows", wait=1800, poll=10, exclusive=True):
            res = patch_rows_by_id(chunk, {"fix_rutherford_and_hot_rows": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def finish(patches: dict, undo: list, apply: bool) -> int:
    if not apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_rutherford_and_hot_rows_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--only", default=",".join(PARTS))
    ap.add_argument("--roll", default=str(REPO / "data" / "rutherford_wildfire_bills.jsonl"))
    ap.add_argument("--roll-read", default="2026-11-25")
    ap.add_argument("--parcels", default=str(REPO / "data" / "plans" / "rutherford_parcels_2026-12-29.json"))
    ap.add_argument("--buncombe", default=str(REPO / "data" / "plans" / "buncombe_building_2026-12-29.json"))
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--plan-out", default="")
    ap.add_argument("--hold-ids", action="append", default=None,
                    help="files of row ids to leave out of the write and of every id list")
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
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0
    parts = {p.strip() for p in args.only.split(",") if p.strip()}
    roll = None
    if parts & {"roll", "names", "phantom"}:
        roll = Roll(json.loads(Path(args.parcels).read_text()), Path(args.roll), args.roll_read)
    buncombe = json.loads(Path(args.buncombe).read_text()) if "phantom" in parts else {}
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    c, held, patches, undo, plan = Counter(), Counter(), {}, {}, {}
    twins: dict = defaultdict(list)
    stacks: dict = {}
    rows_after: dict = {}
    hold = hold_ids(args.hold_ids if args.hold_ids is not None else HOLD_FILES)
    held_parcels: set = set()
    q = ("SELECT id, dedupe_key, doc, shared_refs FROM listings"
         " WHERE county IN ('Rutherford','Buncombe','Pickens','Transylvania') OR doc LIKE '%nc_heir_estate%'")
    for lid, key, doc, refs in conn.execute(q):
        row = shared.inflate(json.loads(doc), refs)
        twin_parcel = (str(row["parcel_id"]).strip() if row.get("county") == "Rutherford"
                       and row.get("parcel_id") and row.get("source") in (HEIR, *ROLL_ROWS) else "")
        if lid in hold:
            held["held by --hold-ids"] += 1
            held_parcels.add(twin_parcel)      # no twin of a held row is hidden
            continue
        if twin_parcel:
            twins[twin_parcel].append(
                (lid, row["source"], people(row.get("owner_name")), row.get("sale_date")))
        already = (row.get("raw") or {}).get("duplicate_of")
        stacks[lid] = (row.get("raw") or {}).get("distress_stack")
        patch, old, why = change_for(row, parts, roll, buncombe, held)
        if twin_parcel:
            rows_after[lid] = row
        if not patch:
            if "twins" in parts and not already:
                plan[lid] = {"id": lid, "key": key, "why": []}
            continue
        c.update(why)
        patches[lid] = dict(patch, _expect_key=key)
        undo[lid] = {"id": lid, "key": key, "old": old}
        plan[lid] = {"id": lid, "key": key, "why": why}
    if "twins" in parts:
        for parcel in held_parcels:
            twins.pop(parcel, None)
        for lid, mark in twin_patches(twins):
            key = plan.get(lid, {}).get("key")
            if key is None:
                continue
            patches.setdefault(lid, {"_expect_key": key}).setdefault("raw", {})["duplicate_of"] = mark
            old_raw = undo.setdefault(lid, {"id": lid, "key": key, "old": {}})["old"].setdefault("raw", {})
            old_raw["duplicate_of"] = None
            # scoring passes leave heir parcels alone, so the twin's stored stack is written here
            patches[lid]["raw"]["distress_stack"] = dict(UNSCORED_STACK)
            old_raw.setdefault("distress_stack", stacks.get(lid))
            plan[lid]["why"].append("twins: marked duplicate of the heir row")
            c["twins: marked duplicate of the heir row"] += 1
            hid = mark["id"]
            take = carry_over(rows_after[hid], rows_after[lid])
            if take:
                hkey = plan[hid]["key"]
                patch = patches.setdefault(hid, {"_expect_key": hkey})
                old = undo.setdefault(hid, {"id": hid, "key": hkey, "old": {}})["old"]
                for k, v in take.items():
                    if k == "judgment_amount":
                        old.setdefault(k, rows_after[hid].get(k))
                        patch[k] = v
                    else:
                        old.setdefault("raw", {}).setdefault(k, (rows_after[hid].get("raw") or {}).get(k))
                        patch.setdefault("raw", {})[k] = v
                    rows_after[hid].setdefault("raw", {})[k] = v
                    c[f"twins: heir row takes {k}"] += 1
                plan[hid]["why"].append("twins: facts carried from the hidden row")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    for k in sorted(held):
        print(f"  held, {k}: {held[k]:,}")
    print(f"rows to write: {len(patches):,}")
    if args.plan_out:
        Path(args.plan_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.plan_out).write_text("".join(
            json.dumps({"id": i, "why": plan[i]["why"]}) + "\n" for i in sorted(patches)))
    if args.ids_out:
        Path(args.ids_out + ".json").write_text(json.dumps(sorted(patches)))
        Path(args.ids_out + ".txt").write_text("".join(f"{i}\n" for i in sorted(patches)))
    return finish(patches, [undo[i] for i in sorted(undo)], args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
