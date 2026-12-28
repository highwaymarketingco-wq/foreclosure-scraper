#!/usr/bin/env python3
"""Carry rows, card values and tax files that sit on a VM back to the Mac board, safely.

Run on the Mac. Nothing is written, started or edited on the VM: `pull` pipes a short
read-only program to `ssh <host> python3 -` and reads its output.

  pull     --host opc@HOST --remote-db PATH OUT.jsonl.gz     VM rows whose key the Mac lacks
  history  ROWS OUT.json --rev REV [--rev REV] [--removed F]  which of them the Mac once had
  rows     ROWS HISTORY UNDO [--apply]                        append them (dry run by default)
  values   RESULTS.jsonl UNDO [--apply]                       qPublic card values
  tax      FILE.jsonl [FILE...] UNDO [--apply]                Wildfire tax-bill files

Every command takes --board (default: BOARD_DB, else the checkout's .board_db_path). Without
--apply the board is opened read-only. --apply must run under the board lock
(scripts/with_board_lock.sh of the checkout that holds the board).

The Mac shell is zsh, which does not split a command kept in a string. Keep it in an array
(M = the checkout that holds the board, W = the checkout that holds this script):

  T=($M/.venv/bin/python $W/scripts/carry_back_vm_rows.py --board $M/board.db)
  "${T[@]}" rows ROWS HISTORY UNDO
  sh $M/scripts/with_board_lock.sh carry_back --wait 900 -- "${T[@]}" rows ROWS HISTORY UNDO --apply

A row is NOT appended when (first reason wins)
  - it is marked not_a_lead_reason, or its auction status is already terminal;
  - it has no street address, no parcel id and no owner name;
  - its parcel id has no digit in it (a scraped header or label);
  - it is a tax row with no owner name, no street address, no tax year and no amount;
  - it is a state lien with no balance left;
  - its only unpaid tax bill is not late yet (current year);
  - the Mac once held its key or property signature (history: a git checkpoint of docs/, or a
    removal undo file) -- a removed, merged or rekeyed row must not come back;
  - it was first seen before the Mac and VM shared the database board (--split-date), so its
    absence on the Mac cannot be told from a removal;
  - it is a sold comparable (raw.sold_comp), unless --allow-sold-comps;
  - its source is disabled in the scraper code, or no scraper class has that source name,
    unless the owner releases it with --allow-source SLUG;
  - it is an exact copy of another row in the same file;
  - sync_missing_rows.plan() holds it (key or signature already on the board).
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import gzip
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import sync_missing_rows as sync  # noqa: E402

from foreclosure_scraper import board_db, tax_calendar, tax_ingest_guard  # noqa: E402
from foreclosure_scraper.models import TERMINAL_AUCTION_STATUSES  # noqa: E402

SPLIT_DATE = "2026-12-21"       # the day the Mac and VM1 moved to copies of one database board
SSH_KEY = str(Path.home() / ".ssh" / "oracle_vm_correct")
WILDFIRE_SLUGS = {"Burke": "counties_nc.burke_wildfire_tax",
                  "Cleveland": "counties_nc.cleveland_wildfire_tax",
                  "Lincoln": "counties_nc.nc_avalon_tax",
                  "McDowell": "counties_nc.nc_avalon_tax"}
TAX_ROW_TYPES = frozenset({"tax_sale", "tax_lien", "tax_bill_not_due", "tax_one_year_late"})
_TAX_YEAR_KEYS = frozenset({"year", "tax_year", "tax_years", "years_unpaid", "years_delinquent",
                            "oldest_delinquent_year"})
_TAX_AMOUNT_KEYS = frozenset({"balance", "amount", "amount_due", "amount_owed", "total_due",
                              "taxes_due", "judgment_amount", "opening_bid"})
_DERIVED_RAW = frozenset({"calc", "grade", "distress_stack", "images"})

_REMOTE_KEYS = """
import gzip, json, sqlite3, sys
c = sqlite3.connect('file:%%s?mode=ro' %% %r, uri=True)
out = gzip.GzipFile(fileobj=sys.stdout.buffer, mode='wb')
for row in c.execute('SELECT id, dedupe_key, source FROM listings ORDER BY id'):
    out.write((json.dumps(list(row)) + '\\n').encode())
out.close()
"""

_REMOTE_ROWS = """
import gzip, json, sqlite3, sys
c = sqlite3.connect('file:%%s?mode=ro' %% %r, uri=True)
blobs = {}
out = gzip.GzipFile(fileobj=sys.stdout.buffer, mode='wb')
for i in %r:
    r = c.execute('SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?', (i,)).fetchone()
    if not r:
        continue
    rec = json.loads(r[1])
    if r[2]:
        raw = rec.get('raw') or {}
        rec['raw'] = raw
        for k, ref in json.loads(r[2]).items():
            if ref not in blobs:
                b = c.execute('SELECT body FROM shared_blobs WHERE ref=?', (ref,)).fetchone()
                blobs[ref] = b[0] if b else 'null'
            raw[k] = json.loads(blobs[ref])
    line = json.dumps({'source_id': i, 'key': r[0], 'rec': rec}, ensure_ascii=False)
    out.write((line + '\\n').encode())
out.close()
"""


def board_path(arg: str | None) -> Path:
    p = Path(arg).expanduser() if arg else board_db.db_path()
    if p is None or not p.exists():
        raise SystemExit("no board database: pass --board or set BOARD_DB")
    return p


def ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=600)


def read_jsonl(path: Path) -> list[dict]:
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def file_md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------- pull

def _ssh_python(host: str, key: str, program: str, out: Path) -> None:
    with open(out, "wb") as f:
        p = subprocess.run(["ssh", "-i", key, "-o", "BatchMode=yes", host, "python3 -"],
                           input=program.encode(), stdout=f, timeout=1800)
    if p.returncode != 0:
        out.unlink(missing_ok=True)
        raise SystemExit(f"ssh read of {host} failed (exit {p.returncode})")


def pull(host: str, key: str, remote_db: str, board: Path, out: Path) -> dict:
    keys_file = out.with_name(out.name + ".keys.gz")
    _ssh_python(host, key, _REMOTE_KEYS % remote_db, keys_file)
    conn = ro(board)
    here = {k for (k,) in conn.execute("SELECT dedupe_key FROM listings")}
    conn.close()
    theirs = read_jsonl(keys_file)
    ids = [i for i, k, _ in theirs if k and k not in here]
    _ssh_python(host, key, _REMOTE_ROWS % (remote_db, ids), out)
    keys_file.unlink()
    return {"vm_rows": len(theirs), "missing_on_mac_rows": len(ids), "out": str(out)}


# ---------------------------------------------------------------------------------- history

def _identity(rec: dict) -> tuple[str | None, set[int]]:
    return board_db._light_key(rec), board_db._row_sig_hashes(rec)


def _scan_blob(args: tuple) -> tuple[str, set, set]:
    repo, rev, path, keys, sigs = args
    blob = subprocess.run(["git", "-C", repo, "cat-file", "blob", f"{rev}:{path}"],
                          capture_output=True, check=True).stdout
    hit_k, hit_s = set(), set()
    for rec in json.loads(gzip.decompress(blob)):
        k, s = _identity(rec)
        if k in keys:
            hit_k.add(k)
        hit_s |= s & sigs
    return rev, hit_k, hit_s


def history(rows: list[dict], revs: list[str], removed: list[Path], repo: Path,
            workers: int = 6) -> tuple[dict[int, str], dict]:
    """{source_id: where the Mac had it} for the rows whose key or signature it once held."""
    ids = {d["source_id"]: _identity(d["rec"]) for d in rows}
    keys = {d["key"] for d in rows}
    sigs = set().union(*[s for _, s in ids.values()]) if ids else set()
    found_k: dict[str, str] = {}
    found_s: dict[int, str] = {}
    scanned = {}
    jobs = []
    for rev in revs:
        names = subprocess.run(["git", "-C", str(repo), "ls-tree", "--name-only", rev, "docs/"],
                               capture_output=True, text=True, check=True).stdout.split()
        parts = [n for n in names if re.fullmatch(r"docs/listings_part_\d+\.json\.gz", n)]
        if not parts:
            raise SystemExit(f"{rev}: no docs/listings_part_*.json.gz; history would be empty")
        scanned[rev] = len(parts)
        jobs += [(str(repo), rev, p, keys, sigs) for p in parts]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for rev, hk, hs in ex.map(_scan_blob, jobs):
            for k in hk:
                found_k.setdefault(k, rev)
            for s in hs:
                found_s.setdefault(s, rev)
    for path in removed:
        op = gzip.open if str(path).endswith(".gz") else open
        with op(path, "rt", encoding="utf-8") as f:
            text = f.read()
        try:
            items = [json.loads(ln) for ln in text.splitlines() if ln.strip()]
        except ValueError:
            items = [json.loads(text)]
        for rec in _records_in(items):
            k, s = _identity(rec)
            if k:
                found_k.setdefault(k, path.name)
            for x in s:
                found_s.setdefault(x, path.name)
    out: dict[int, str] = {}
    for d in rows:
        where = found_k.get(d["key"])
        if where is None:
            where = next((found_s[s] for s in ids[d["source_id"]][1] if s in found_s), None)
        if where is not None:
            out[d["source_id"]] = where
    return out, scanned


def _records_in(obj):
    """Every listing-shaped dict inside a removal undo file, however it is nested."""
    if isinstance(obj, dict):
        if "source" in obj and "source_url" in obj:
            yield obj
        else:
            for v in obj.values():
                yield from _records_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _records_in(v)


# ------------------------------------------------------------------------------------- rows

def source_registry() -> tuple[frozenset[str], frozenset[str]]:
    """(every scraper source name, the names whose every class says disabled = True)."""
    with contextlib.redirect_stdout(sys.stderr):    # discovery logs; stdout is the report
        from foreclosure_scraper.scrapers._registry import all_scrapers
        classes = all_scrapers()
    flags: dict = collections.defaultdict(list)
    for c in classes:
        flags[c.slug].append(bool(c.disabled))
    if not flags:
        raise SystemExit("no scraper classes found: cannot tell which sources are disabled")
    return frozenset(flags), frozenset(s for s, v in flags.items() if all(v))


def _has_value(obj, keys: frozenset) -> bool:
    """True when any of `keys`, at any depth of obj, holds a non-empty, non-zero value."""
    if isinstance(obj, dict):
        return any((k in keys and v not in (None, "", 0, [], {})) or _has_value(v, keys)
                   for k, v in obj.items() if k not in _DERIVED_RAW)
    if isinstance(obj, list):
        return any(_has_value(v, keys) for v in obj)
    return False


def hold_reason(rec: dict, today: date | None = None) -> str | None:
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if rec.get("not_a_lead_reason") or raw.get("not_a_lead_reason"):
        return "not_a_lead"
    if str(rec.get("auction_status") or "").lower() in TERMINAL_AUCTION_STATUSES:
        return "terminal_status"
    if not any(str(rec.get(f) or "").strip() for f in ("street_address", "parcel_id",
                                                       "owner_name")):
        return "no_address_no_parcel_no_owner"
    pid = str(rec.get("parcel_id") or "").strip()
    if pid and not re.search(r"\d", pid):
        return "parcel_id_without_digit"
    if (str(rec.get("listing_type") or "") in TAX_ROW_TYPES
            and not str(rec.get("owner_name") or "").strip()
            and not str(rec.get("street_address") or "").strip()
            and not _has_value(rec, _TAX_YEAR_KEYS)
            and not _has_value(rec, _TAX_AMOUNT_KEYS)):
        return "tax_row_with_no_owner_address_year_or_amount"
    lien = raw.get("sc_dew_lien_registry")
    if isinstance(lien, dict) and lien.get("balance") is not None and float(lien["balance"]) <= 0:
        return "lien_with_no_balance"
    if tax_ingest_guard.verdict(rec, today) == "not_yet_due":
        return "current_year_tax_only"
    return None


def _content(d: dict) -> str:
    rec = {k: v for k, v in d["rec"].items() if k not in ("first_seen", "last_seen", "raw")}
    raw = d["rec"].get("raw") or {}
    own = {k: raw[k] for k in raw if k not in ("distress_stack", "calc", "grade", "images",
                                                "is_new", "first_seen_run", "landed_by")}
    return d["key"] + json.dumps([rec, own], sort_keys=True, default=str)


def select_rows(rows: list[dict], was_on_mac: dict[int, str], split_date: str,
                today: date | None = None, *, known: frozenset | None = None,
                disabled: frozenset = frozenset(), allowed: frozenset = frozenset(),
                allow_sold: bool = False) -> tuple[list[dict], collections.Counter]:
    """(rows to hand to sync.plan, count held per reason). known/disabled come from
    source_registry(); allowed names the sources the owner released."""
    why: collections.Counter = collections.Counter()
    keep, seen = [], set()
    for d in rows:
        reason = hold_reason(d["rec"], today)
        if reason is None and d["source_id"] in was_on_mac:
            reason = "mac_once_had_it_removed_or_rekeyed"
        if reason is None and split_date and str(d["rec"].get("first_seen") or "")[:10] < split_date:
            reason = "first_seen_before_split"
        raw = d["rec"].get("raw")
        if reason is None and not allow_sold and isinstance(raw, dict) and raw.get("sold_comp"):
            reason = "sold_comp"
        src = str(d["rec"].get("source") or "")
        if reason is None and src not in allowed:
            if src in disabled:
                reason = "disabled_source"
            elif known is not None and src not in known:
                reason = "source_not_in_scraper_code"
        if reason is None:
            c = _content(d)
            if c in seen:
                reason = "exact_copy_in_file"
            seen.add(c)
        if reason:
            why[reason] += 1
        else:
            keep.append(d)
    return keep, why


def held_sources(rows: list[dict], known: frozenset, disabled: frozenset,
                 allowed: frozenset) -> dict:
    """Rows per disabled or unknown source in the file, for the owner to decide on."""
    c = collections.Counter(str(d["rec"].get("source") or "") for d in rows)
    return {s: n for s, n in c.most_common() if s not in allowed
            and (s in disabled or s not in known)}


def append_rows(rows: list[dict], board: Path, undo: Path, *, apply: bool) -> dict:
    if not rows:
        return {"to_append": 0}
    if not apply:
        conn = ro(board)
        try:
            _, stats = sync.plan(conn, rows, set())
        finally:
            conn.close()
        return stats
    os.environ["BOARD_DB"] = str(board)
    return sync.apply_rows(rows, undo, set(), apply=True)


# ----------------------------------------------------------------------------------- values

def _norm_pid(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def plan_values(results: list[dict], conn: sqlite3.Connection) -> tuple[dict, dict]:
    """(patches by row id, stats). A card value goes only to an SC row of the same county and
    exact street address that has neither market nor assessed value; a row whose parcel id is
    not the card's, or an address carried by rows of two different parcels, is held."""
    why: collections.Counter = collections.Counter()
    latest = {(r.get("county"), r.get("street_address")): r for r in results}
    good = {}
    for k, r in latest.items():
        if r.get("state") != "card":
            why["no_card"] += 1
        elif not r.get("address_on_card"):
            why["card_address_unconfirmed"] += 1
        elif not r.get("market_value") or not 0 < float(r["market_value"]) < 50_000_000:
            why["no_usable_value"] += 1
        else:
            good[k] = r
    rows: dict = collections.defaultdict(list)
    for county in sorted({c for c, _ in good}):
        for lid, key, doc in conn.execute(
                "SELECT id, dedupe_key, doc FROM listings WHERE state='SC' AND county=?", (county,)):
            rec = json.loads(doc)
            k = (county, (rec.get("street_address") or "").strip())
            if k in good:
                rows[k].append((lid, key, rec))
    patches: dict[int, dict] = {}
    for k, r in good.items():
        here = rows.get(k)
        if not here:
            why["address_not_on_board"] += 1
            continue
        if len({_norm_pid(x[2].get("parcel_id")) for x in here if x[2].get("parcel_id")}) > 1:
            why["address_on_two_parcels"] += 1
            continue
        m = re.search(r"KeyValue=([^&]+)", r.get("url") or "")
        card_pid = _norm_pid(m.group(1).replace("%20", "")) if m else ""
        for lid, key, rec in here:
            if rec.get("market_value") or rec.get("assessed_value"):
                why["row_already_has_value"] += 1
                continue
            pid = _norm_pid(rec.get("parcel_id"))
            if pid and card_pid and pid.rstrip("0") != card_pid.rstrip("0"):
                why["parcel_differs_from_card"] += 1
                continue
            patch = {"_expect_key": key, "market_value": float(r["market_value"]),
                     "raw": {"qpublic_card_value": {
                         "market_value": float(r["market_value"]), "source_url": r.get("url"),
                         "card_parcel": card_pid or None, "matched_on": "county+street_address",
                         "read_at": time.strftime("%Y-%m-%d", time.gmtime(r.get("ts") or 0))}}}
            if r.get("living_sqft") and not rec.get("living_sqft"):
                patch["living_sqft"] = r["living_sqft"]
            patches[lid] = patch
    return patches, {"results": len(results), "addresses": len(latest),
                     "rows_to_patch": len(patches), "held": dict(why)}


def apply_values(patches: dict, board: Path, undo: Path) -> dict:
    os.environ["BOARD_DB"] = str(board)
    if undo.exists():
        raise FileExistsError(f"{undo} exists; an undo file is never overwritten")
    undo.parent.mkdir(parents=True, exist_ok=True)
    with open(undo, "x", encoding="utf-8") as f:
        json.dump({"what": "values patched by carry_back_vm_rows.py values; before the patch the "
                           "listed fields were empty; undo = empty them and drop "
                           "raw.qpublic_card_value",
                   "rows": [{"id": i, "key": p["_expect_key"],
                             "fields": [k for k in p if k not in ("raw", "_expect_key")]}
                            for i, p in patches.items()]}, f)
        f.flush()
        os.fsync(f.fileno())
    return board_db.patch_rows_by_id(patches, {})


# -------------------------------------------------------------------------------------- tax

def tax_rows(files: list[Path], today: date | None = None) -> tuple[list[dict], dict]:
    """Wildfire bill files -> parcel rows that have at least one LATE levy year."""
    from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
    from foreclosure_scraper.scrapers.counties_nc import avalon_burke_cleveland_tax as av

    bills: dict = collections.defaultdict(list)
    for f in files:
        for rec in read_jsonl(f):
            bills[rec.get("_county")].append(rec)
    out, stats, n = [], {}, 0
    for county, recs in sorted(bills.items()):
        if county not in WILDFIRE_SLUGS:
            raise SystemExit(f"unknown county in tax file: {county}")
        listings = av._records_to_listings(recs, county, av.DEFAULT_API_HOST,
                                           WILDFIRE_SLUGS[county])
        late = [li for li in listings if tax_calendar.completed_delinquent_years(
            li.raw["avalon_wildfire"]["tax_years"], "NC", county, today)]
        stats[county] = {"bills": len(recs), "parcels": len(listings),
                         "current_year_only_dropped": len(listings) - len(late),
                         "parcels_with_a_late_year": len(late)}
        enrich_tax_owed(late)
        for li in late:
            li.raw["landed_by"] = "scripts/carry_back_vm_rows.py"
            n += 1
            out.append({"source_id": n, "key": li.dedupe_key(), "rec": li.model_dump(mode="json")})
    return out, stats


# ------------------------------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull")
    p.add_argument("out", type=Path)
    p.add_argument("--host", required=True)
    p.add_argument("--ssh-key", default=SSH_KEY)
    p.add_argument("--remote-db", default="/home/opc/board.db")
    p = sub.add_parser("history")
    p.add_argument("rows", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--rev", action="append", required=True)
    p.add_argument("--removed", action="append", type=Path, default=[])
    p.add_argument("--repo", type=Path, default=REPO)
    p.add_argument("--workers", type=int, default=6)
    p = sub.add_parser("rows")
    p.add_argument("rows", type=Path)
    p.add_argument("history", type=Path)
    p.add_argument("undo", type=Path)
    p.add_argument("--split-date", default=SPLIT_DATE)
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("values")
    p.add_argument("results", type=Path)
    p.add_argument("undo", type=Path)
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("tax")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("undo", type=Path)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--rev", action="append", default=[])
    p.add_argument("--removed", action="append", type=Path, default=[])
    p.add_argument("--repo", type=Path, default=REPO)
    for q in (sub.choices["rows"], sub.choices["tax"]):
        q.add_argument("--allow-source", action="append", default=[],
                       help="owner's release of one disabled source (repeat per source)")
    sub.choices["rows"].add_argument("--allow-sold-comps", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "history":
        found, scanned = history(read_jsonl(a.rows), a.rev, a.removed, a.repo, a.workers)
        a.out.write_text(json.dumps({"rows_md5": file_md5(a.rows), "scanned": scanned,
                                     "removed_files": [str(p) for p in a.removed],
                                     "was_on_mac": found}))
        out = {"was_on_mac_rows": len(found), "by_where": dict(collections.Counter(found.values())),
               "scanned": scanned}
    elif a.cmd == "pull":
        out = pull(a.host, a.ssh_key, a.remote_db, board_path(a.board), a.out)
    elif a.cmd == "rows":
        hist = json.loads(a.history.read_text())
        if hist.get("rows_md5") != file_md5(a.rows):
            raise SystemExit("the history file was made for a different rows file; run history")
        rows = read_jsonl(a.rows)
        known, disabled = source_registry()
        allowed = frozenset(a.allow_source)
        keep, why = select_rows(rows, {int(k): v for k, v in hist["was_on_mac"].items()},
                                a.split_date, known=known, disabled=disabled, allowed=allowed,
                                allow_sold=a.allow_sold_comps)
        out = {"candidates": len(rows), "held_before_plan": dict(why),
               "rows_in_file_by_disabled_or_unknown_source": held_sources(rows, known, disabled,
                                                                          allowed),
               "released_sources": sorted(allowed),
               "board": append_rows(keep, board_path(a.board), a.undo, apply=a.apply)}
    elif a.cmd == "values":
        board = board_path(a.board)
        conn = ro(board)
        patches, out = plan_values(read_jsonl(a.results), conn)
        conn.close()
        if a.apply and patches:
            out["applied"] = apply_values(patches, board, a.undo)
    else:
        rows, stats = tax_rows(a.files)
        board = board_path(a.board)
        known, disabled = source_registry()
        gate = {"known": known, "disabled": disabled, "allowed": frozenset(a.allow_source)}
        keep, why = select_rows(rows, {}, "", **gate)
        conn = ro(board)
        fresh, _ = sync.plan(conn, keep, set())
        conn.close()
        if fresh and a.rev:
            found, _ = history(fresh, a.rev, a.removed, a.repo)
            keep, more = select_rows(keep, found, "", **gate)
            why.update(more)
        elif fresh and a.apply:
            raise SystemExit(f"{len(fresh)} parcel(s) would be appended: give --rev (and "
                             "--removed) so removed rows are checked first")
        out = {"counties": stats, "held_before_plan": dict(why),
               "board": append_rows(keep, board, a.undo, apply=a.apply)}
    if a.cmd in ("rows", "values", "tax") and not a.apply:
        print("DRY RUN, nothing written")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
