#!/usr/bin/env python3
"""Keep each property-tax row's type in step with how many completed late years it has.

OWNER DECISION 2026-12-22: a tax lead needs 2 or more COMPLETED delinquent years (a levy year
counts once its bill is past the state's late date; tax_calendar). The number is the owner's;
the NC/SC legal timeline is unconfirmed. So a tax_lien / tax_sale row is moved to

  tax_bill_not_due    its only unpaid bill is the current one, not late yet
  tax_one_year_late   exactly one completed late year (a watch list)

and back to its own type (kept in raw.tax_label.was_type) when a later year count says 2 or
more, or the count can no longer be read. Nothing else on the row changes; neither type
scores. One definition, tax_ingest_guard.label_for, which is the scorer's own reading. Rows
whose year count cannot be determined keep their state and are counted, not guessed.

Prints, per source, how many rows are: not due, one year, 2 to 4, 5 or more, unknown.
Dry run by default. --apply writes by row id under the board lock, with an undo file.
The one-year part applies only to sources in distress_score.YEAR_ENUMERATING_SOURCES.

  scripts/tax_label_sync.py [--per-source-out FILE] [--sample-out FILE --sample 20]
  scripts/tax_label_sync.py --careful --plan-out data/plans/FILE.jsonl
  scripts/tax_label_sync.py --undo data/undo/FILE.jsonl [--apply]
  scripts/tax_label_sync.py --apply [--only not_due|one_year] [--min-free-gb 6] [--stop-at-minute 55]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import distress_score as ds  # noqa: E402
from foreclosure_scraper import tax_ingest_guard as guard  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
FAMILY = ("tax_lien", "tax_sale") + guard.LABEL_TYPES
BUCKETS = ("not_due", "one_year_late", "2_to_4_years", "5_plus_years", "years_unknown")
ONLY = {"not_due": "tax_bill_not_due", "one_year": "tax_one_year_late"}


def restore_blocked(cur: str, want: str, was: str, standing_kind: str) -> bool:
    """With --restore-needs-years: a watch-list label goes back to the row's own type only when
    the row's own record shows 2 or more completed unpaid years. An unknown year count (a rebuilt
    record with no year list, or a row marked tax_data_unverified) keeps the label it has.
    Used for the PTS Cloud re-sync of 2026-12-23: 5,022 rows restored, 2,415 kept."""
    return (cur in guard.LABEL_TYPES and want == was
            and standing_kind not in ("2_to_4_years", "5_plus_years"))


#: signals on a row that take it out of the year rule (docs/DPA_LEAD_RULES.md 1.2)
SCOPE_SIGNALS = frozenset({"estate_lead", "probate_deed", "probate", "obituary", "life_estate", "sos_dissolution",
                           "lis_pendens", "foreclosure_sale", "sheriff_sale", "auction", "hoa_sale"})
#: a single unpaid year this many years back or older is not moved: the owner has not ruled on it
OLD_YEARS = 3


ESTATE_WORDS = re.compile(r"\b(HEIRS?|ESTATE|EST OF|DECEASED|DECD)\b")
#: words in a roll's owner line that are not a surname
NOT_NAMES = frozenset({"HEIRS", "HEIR", "ESTATE", "EST", "DECEASED", "DECD", "THE", "AND", "ETAL", "REAL",
                       "LLC", "INC", "TRUST", "TRUSTEE", "CORP", "FAMILY", "LIVING", "PROPERTIES"})


def _name_words(text) -> set:
    return {w for w in re.findall(r"[A-Z]{3,}", str(text or "").upper()) if w not in NOT_NAMES}


def estate_named_for_owner(li) -> bool:
    """Does an owner line on the row (a tax roll block, the mailing or description) name the heirs
    or estate of someone sharing a surname with the row's owner?"""
    raw = li.raw if isinstance(li.raw, dict) else {}
    lines, stack = [li.description, li.owner_name, li.defendant], [
        v for k, v in raw.items() if k not in ("verification", "heir_research")]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            lines.extend(x for k, x in v.items() if "owner" in str(k).lower() and isinstance(x, str))
            stack.extend(x for x in v.values() if isinstance(x, (dict, list)))
        elif isinstance(v, list):
            stack.extend(v)
    mine = _name_words(li.owner_name) | _name_words(li.defendant)
    for line in lines:
        text = str(line or "").upper()
        if ESTATE_WORDS.search(text) and (not mine or mine & _name_words(text)):
            return True
    return False


def scope_guard_reason(li) -> str:
    """Why a row is outside the plain-tax-balance year rule, or ''."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    if li.sale_date:
        return "a sale date"
    for key in ("foreclosure_stage", "heir_estate", "probate", "sos_dissolution"):
        if raw.get(key):
            return key
    heir = raw.get("heir_research")
    if isinstance(heir, dict) and str(heir.get("death_status") or "") not in ("", "unproven"):
        return "death on record"
    stack = raw.get("distress_stack")
    hit = SCOPE_SIGNALS & {str(x) for x in (stack.get("signals") or [])} if isinstance(stack, dict) else set()
    if hit:
        return sorted(hit)[0]
    if estate_named_for_owner(li):
        return "heirs or estate named on the roll"
    events = raw.get("life_events")
    if events and re.search(r"deceas|death|died|estate|probate|heir", json.dumps(events, default=str), re.I):
        return "death in life_events"
    return ""


def newest_unpaid_year(li):
    """The newest unpaid levy year, or None. A confirmed county check that lists years is the
    answer by itself: the source's older claim does not add a year the county shows settled."""
    checked: set = set()
    for rec in (li.raw or {}).get("verification") or []:
        if isinstance(rec, dict) and rec.get("signal") == "tax_lien" and rec.get("verdict") == "confirmed":
            ev = rec.get("evidence") or {}
            for key in ("delinquent_by_year", "late_years_owed"):
                if isinstance(ev.get(key), dict):
                    checked |= {int(y) for y in ev[key] if str(y).isdigit()}
    if checked:
        return max(checked)
    years = set(guard.unpaid_years(li) or [])
    owed = (li.raw or {}).get("tax_owed")
    if isinstance(owed, dict) and isinstance(owed.get("delinquent_years"), list):
        years |= {int(y) for y in owed["delinquent_years"] if str(y).isdigit()}
    return max(years) if years else None


def careful_hold(li, cur: str, want: str, was: str, standing_kind: str, today: date) -> str:
    """--careful: why this type change is left for a person, or ''."""
    if want in guard.LABEL_TYPES and cur not in guard.LABEL_TYPES:
        reason = scope_guard_reason(li)
        if reason:
            return f"relabel held: {reason}"
        year = newest_unpaid_year(li)
        if want == "tax_one_year_late" and year is not None and year <= today.year - OLD_YEARS:
            return "relabel held: its one unpaid year is old (owner has not ruled)"
    if cur in guard.LABEL_TYPES and want == was and standing_kind not in ("2_to_4_years", "5_plus_years"):
        sc_confirmed = str(li.state or "").upper() == "SC" and {
            r.get("verdict") for r in (li.raw or {}).get("verification") or []
            if isinstance(r, dict) and r.get("signal") == "tax_lien"} == {"confirmed"}
        if not sc_confirmed:
            return f"restore held: no 2+ year record on the row ({standing_kind})"
    return ""


def undo(path: Path, apply: bool, batch: int = 2000) -> int:
    """Put back the listing_type and tax_label an earlier --apply changed."""
    rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    first = {}
    for r in rows:
        first.setdefault(str(r["id"]), r)
    print(f"undo file: {len(first):,} rows")
    if not apply:
        print("DRY RUN: nothing written.")
        return 0
    items, done = list(first.values()), 0
    for i in range(0, len(items), batch):
        patches = {r["id"]: {"_expect_key": r["key"], "listing_type": r["listing_type"],
                             "raw": {guard.MARK: r["tax_label"] if r["tax_label"] is not None
                                     else board_db.DELETE_RAW_FIELD}}
                   for r in items[i:i + batch]}
        with board_lock(REPO, owner="tax_label_sync", wait=1800, poll=10):
            res = patch_rows_by_id(patches, {"tax_label_sync_undo": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    print(f"RESTORED: {done:,} rows.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only", choices=sorted(ONLY), help="apply only this label (restores are always applied)")
    ap.add_argument("--state", default="", help="only rows of this state (NC or SC); others are not read")
    ap.add_argument("--as-of", default="")
    ap.add_argument("--per-source-out", default="")
    ap.add_argument("--restore-needs-years", action="store_true",
                    help="a label is taken off only when the row's own record shows 2 or more completed unpaid years")
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--sample-out", default="")
    ap.add_argument("--batch", type=int, default=2000)
    ap.add_argument("--min-free-gb", type=float, default=0.0)
    ap.add_argument("--stop-at-minute", type=int, default=-1)
    ap.add_argument("--careful", action="store_true",
                    help="hold rows outside the year rule's scope, single old years, and restores without 2+ years")
    ap.add_argument("--plan-out", default="", help="write the planned changes (ids and types, no personal data)")
    ap.add_argument("--undo", default="", help="an undo file from an earlier --apply; with --apply puts it back")
    args = ap.parse_args(argv)
    if args.undo:
        return undo(Path(args.undo), args.apply, args.batch)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    # a dry run cannot write (no schema statement); --apply writes through patch_rows_by_id
    conn = board_db.connect() if args.apply else board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    per_source = defaultdict(Counter)
    c, moves = Counter(), Counter()
    by_src_moves = Counter()
    plan = []                                    # (id, key, new type, mark or None, old type, old mark)
    samples = defaultdict(list)
    rnd = random.Random(20261222)
    q = ("SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE json_extract(doc,'$.listing_type') IN (%s)"
         % ",".join("?" * len(FAMILY)))
    for lid, key, doc, refs in conn.execute(q, FAMILY):
        rec = shared.inflate(json.loads(doc), refs)
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001
            c["could not be read as a listing: left"] += 1
            continue
        if args.state and str(li.state or "").upper() != args.state.upper():
            c[f"other state: not in this run (--state {args.state})"] += 1
            continue
        cur = li.listing_type.value
        raw = li.raw if isinstance(li.raw, dict) else {}
        old_mark = raw.get(guard.MARK) if isinstance(raw.get(guard.MARK), dict) else None
        was = str((old_mark or {}).get("was_type") or "tax_lien") if cur in guard.LABEL_TYPES else cur
        base = li if cur == was else li.model_copy(update={"listing_type": type(li.listing_type)(was)})
        standing = ds.tax_years_standing(base, today)
        src = str(li.source or "")
        if standing is None:
            per_source[src]["another agency's lien (not a property-tax row)"] += 1
            continue
        per_source[src][standing[0]] += 1
        c["property-tax rows read"] += 1
        lab = guard.label_for(li, today)
        want = lab[0] if lab else was
        if standing[0] in ds.TAX_LABELS and not lab:
            c[f"{standing[0]} by the year count, but left: found paid or not owed, or the scorer still credits it"] += 1
        if args.restore_needs_years and restore_blocked(cur, want, was, standing[0]):
            c[f"label kept: no 2+ year record on the row ({standing[0]}"
              + (", tax data unverified)" if raw.get("tax_data_unverified") else ")")] += 1
            continue
        if want == cur:
            continue
        if args.careful:
            why = careful_hold(li, cur, want, was, standing[0], today)
            if why:
                c[why] += 1
                continue
        if args.only and want in guard.LABEL_TYPES and want != ONLY[args.only]:
            c[f"would become {want}: not in this run (--only {args.only})"] += 1
            continue
        moves[(cur, want)] += 1
        by_src_moves[(src, cur, want)] += 1
        mark = guard.mark_block(want, was, lab[1], today) if lab else None
        plan.append((lid, key, want, mark, cur, old_mark))
        if args.sample:
            bucket = samples[want if want in guard.LABEL_TYPES else f'restore:{li.state}']
            item = {"id": lid, "source": src, "state": li.state, "county": li.county, "parcel": li.parcel_id,
                    "from": cur, "to": want, "standing": standing,
                    "tax_owed": {k: (raw.get("tax_owed") or {}).get(k) for k in
                                 ("balance", "year", "years_delinquent", "delinquent_years", "not_yet_late_years",
                                  "unpaid_bill_years", "years_basis", "basis")} if isinstance(raw.get("tax_owed"), dict) else None,
                    "year_lists": {n: {k: b.get(k) for k in ("years_unpaid", "all_unpaid_years", "years", "bill_years", "TAXYEAR", "ACCTNO")
                                       if b.get(k) is not None}
                                   for n, b in raw.items() if isinstance(b, dict) and ("tax" in n or n.endswith("_roll") or "arcgis" in n)},
                    "sale_date": str(li.sale_date) if li.sale_date else None,
                    "verdicts": [(r.get("signal"), r.get("verdict")) for r in raw.get("verification") or [] if isinstance(r, dict)],
                    "stored_tier": (raw.get("distress_stack") or {}).get("tier") if isinstance(raw.get("distress_stack"), dict) else None}
            if len(bucket) < args.sample:
                bucket.append(item)
            else:
                j = rnd.randrange(moves[(cur, want)])
                if j < args.sample:
                    bucket[j] = item
    print(f"as of {today}; one-year rule {'ON' if ds.one_year_rule_on() else 'OFF (TAX_ONE_YEAR_RULE=0)'}")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    tot = Counter()
    for s_, cc in per_source.items():
        tot.update(cc)
    print("all sources: " + "; ".join(f"{b} {tot[b]:,}" for b in BUCKETS))
    print("source | not due | one year | 2 to 4 | 5 or more | unknown")
    for s_, cc in sorted(per_source.items(), key=lambda x: -sum(x[1][b] for b in BUCKETS)):
        if sum(cc[b] for b in BUCKETS):
            print(f"  {s_} | " + " | ".join(f"{cc[b]:,}" for b in BUCKETS))
    print("type changes:")
    for (a, b), n in sorted(moves.items(), key=lambda x: -x[1]):
        print(f"  {a} -> {b}: {n:,}")
    print("type changes by source:")
    for (s_, a_, b_), n in sorted(by_src_moves.items(), key=lambda x: -x[1])[:40]:
        print(f"  {s_}: {a_} -> {b_}: {n:,}")
    if args.per_source_out:
        Path(args.per_source_out).write_text(json.dumps({s_: dict(cc) for s_, cc in per_source.items()}, indent=1))
    if args.sample_out:
        Path(args.sample_out).write_text(json.dumps(samples, indent=1, default=str))
    if args.plan_out:
        Path(args.plan_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.plan_out).write_text("".join(
            json.dumps({"id": lid, "from": cur, "to": want}) + "\n" for lid, _k, want, _m, cur, _o in plan))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    undo_path = UNDO_DIR / f"tax_label_sync_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    done = 0
    for i in range(0, len(plan), args.batch):
        if args.stop_at_minute >= 0 and time.gmtime().tm_min >= args.stop_at_minute:
            print(f"STOPPED at minute {time.gmtime().tm_min} of the hour; {done:,} rows written. Re-run to continue.")
            break
        if args.min_free_gb and shutil.disk_usage(str(board_db.db_path().parent)).free / 1e9 < args.min_free_gb:
            print(f"STOPPED: under {args.min_free_gb} GB free; {done:,} rows written. Re-run to continue.")
            break
        chunk = plan[i:i + args.batch]
        with open(undo_path, "a") as fh:
            for lid, key, want, mark, cur, old_mark in chunk:
                fh.write(json.dumps({"id": lid, "key": key, "listing_type": cur, "tax_label": old_mark}) + "\n")
        patches = {lid: {"_expect_key": key, "listing_type": want,
                         "raw": {guard.MARK: mark if mark is not None else board_db.DELETE_RAW_FIELD}}
                   for lid, key, want, mark, cur, old_mark in chunk}
        with board_lock(REPO, owner="tax_label_sync", wait=1800, poll=10):
            res = patch_rows_by_id(patches, {"tax_label_sync": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    print(f"APPLIED: {done:,} rows written of {len(plan):,} planned. undo file: {undo_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
