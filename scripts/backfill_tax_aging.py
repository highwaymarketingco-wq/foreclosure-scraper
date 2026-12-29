#!/usr/bin/env python3
"""Run enrichment_tax_owed over the published board to recover delinquent-tax YEAR.

Why this exists: tax delinquency is the primary lead filter for this business,
and the operative cut is "2-3 years behind" - one year is too early, the owner
still believes they will catch up. On the published board only 2.6% of the
90,414 tax-delinquent leads carry a usable year, so that filter can be applied
to almost nothing.

The three bugs that caused it (RAW_KEEP stripping source sub-dicts, the generic
scan self-matching raw['tax_owed'] from a prior run, and _SOURCES covering only
3 sources) were all FIXED in code on 2026-08-24 but only committed in the
2026-08-30 WIP snapshot - after the last successful board build on 2026-08-27.
So the fix has never actually run against the board. This runs it.

enrich_tax_owed is pure offline (no network). Fills only; never adds or removes
a row, so the count guard is untouched.

REWRITTEN TWICE 2026-11-10 (gap-sweep wave 2, tax_aging_surfaced investigation).

Attempt 1 called load_board() unconditionally, which at this board's size
(474k+ rows / 5.1GB+ raw, climbing) risks the memory exhaustion this project
has already hit multiple times (feedback_load_board_scale_blowup memory).

Attempt 2 tried the backfill_multiyear_tax_restatement.py trick -- stream the
whole board once into ONE Python list of cheap Listing.model_construct()s,
reasoning that skipping full Pydantic validation would make holding all 474k
rows affordable. Measured live on the VM (24GB RAM): peak RSS climbed past
13GB, then past 18GB on a second, "optimized" attempt that only trimmed one
of several per-row copies -- and briefly pushed the whole VM to 19GB used /
4.7GB of 5GB swap consumed, a genuine near-OOM caught and killed live. The
flaw in the reasoning: enrich_tax_owed() needs the WHOLE board in memory
together only because its own cross-reference pass (pass 2) looks up other
rows by key -- and holding 474k rows' raw dicts (which is where the real size
lives, not Listing's own ~60 other fields) was never actually cheap just
because Listing.model_validate() was skipped.

THE ACTUAL FIX: enrich_tax_owed()'s cross-reference index
(enrichment_tax_owed._county_county_key()) is keyed by (state, county,
parcel) -- a cross-reference can NEVER match across two different counties.
So the whole-board dependency is false: processing ONE (state, county) at a
time through enrich_tax_owed() gives IDENTICAL cross-reference results to
processing the whole board at once, while bounding peak memory to the
largest single county's row count (a small fraction of 474k) instead of the
whole board.

Two-pass design:
  Pass A streams the board ONCE (iter_board_rows(), never load_board()) and
  writes each row needing inspection into one per-(state,county) JSONL temp
  file on disk (only the LIGHT fields enrich_tax_owed()/the stats helpers
  read -- raw/source/parcel_id/state/county/listing_type/the dedupe-key
  fields -- never the whole row). This bounds Pass A's own memory to one
  row at a time, trading disk for RAM (the VM has 135GB+ free; memory was
  the scarce resource, confirmed live).
  Pass B processes each county's temp file independently: load just that
  county's light Listings, run the REAL enrich_tax_owed() unmodified (same
  "don't re-derive the production function" discipline backfill_tax_aging_
  surfaced.py already established), diff before/after 'tax_owed', stage
  patches keyed by dedupe_key with a collision guard counted over the WHOLE
  board in Pass A (board_key_counts): a key carried by more than one board row
  is never patched. It was counted per county until 2026-12-21, on the wrong
  assumption that every key includes the county (addr:, url: and case: keys
  do not).
  Patches accumulate in one dict across all counties (patches are tiny --
  one dedupe_key + one tax_owed sub-dict -- nothing like holding full rows)
  and are written at the end via patch_existing_rows() in CHECKPOINT_EVERY
  chunks, same as before.

HONEST CAVEAT: enrich_tax_owed()'s own Pass 0 (tax_binding.scrub_unbound_tax,
a protective step that strips a tax block when it looks shared/copied across
MANY different properties -- see MASS_COPY_PROPERTIES) runs over whatever
`listings` it's given. Scoping that to one county at a time means a
mass-copy artifact that happened to span MULTIPLE counties (not verified
either way -- the one calibration example in that module's own comments,
Lincoln, is single-county) would be scrubbed less aggressively than a true
whole-board pass. This is a fail-OPEN risk (slightly less scrubbing of a
rare cross-county edge case), not a fail-CLOSED one (no new bad data gets
introduced) -- an accepted, explicitly logged tradeoff against the
alternative (an 18GB+ single-process peak that already forced an emergency
kill once) rather than a silent one.

A save that would lower the stored years_delinquent or balance is always held: a source
block on the row can cover fewer bills than the one the stored figure came from (a multi-year
list block over a county roll block), and this offline pass cannot tell which is complete.

    python scripts/backfill_tax_aging.py --dry-run
    python scripts/backfill_tax_aging.py
    python scripts/backfill_tax_aging.py --undo data/undo/FILE.jsonl [--dry-run]

Before each save the pass appends the old tax_owed of every row it is about to write to
data/undo/backfill_tax_aging_<stamp>.jsonl; --undo puts those back on rows that still hold
exactly what this pass wrote.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
DOCS = REPO / "docs"
NOW_YEAR = 2026
UNDO_DIR = REPO / "data" / "undo"

_YEARISH = ("year", "tax_year", "first_cycle", "latest_cycle", "bill_year",
            "oldest_year", "bill_years", "tax_years", "year_span")

#: fields enrich_tax_owed() and _stats()/_year_of()/dedupe_key() read -- same idea as
#: backfill_multiyear_tax_restatement.py's _LIGHT_FIELDS / _APPEND_SIG_FIELDS.
_LIGHT_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                  "case_number", "source_url", "listing_type", "source", "raw")

CHECKPOINT_EVERY = 20_000  # rows between patch_existing_rows() writes


def _row_key(rec: dict) -> str | None:
    """dedupe_key() of a board row dict, or None when it is too malformed to key (such a row
    is simply unpatchable). The one place both the board-wide count and the patch key come
    from, so they cannot disagree."""
    from foreclosure_scraper.models import Listing
    try:
        return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS}).dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def _year_of(li) -> int | None:
    raw = li.raw if isinstance(getattr(li, "raw", None), dict) else {}
    to = raw.get("tax_owed") or {}
    if not isinstance(to, dict):
        return None
    for k in _YEARISH:
        v = to.get(k)
        if isinstance(v, int) and 1990 < v <= NOW_YEAR:
            return v
        if isinstance(v, str):
            m = re.search(r"(19|20)\d{2}", v)
            if m:
                y = int(m.group(0))
                if 1990 < y <= NOW_YEAR:
                    return y
        if isinstance(v, list) and v:
            ys = [int(re.search(r"(19|20)\d{2}", str(x)).group(0))
                  for x in v if re.search(r"(19|20)\d{2}", str(x))]
            ys = [y for y in ys if 1990 < y <= NOW_YEAR]
            if ys:
                return min(ys)
    return None


def _stats_update(s, li) -> None:
    raw = li.raw if isinstance(getattr(li, "raw", None), dict) else {}
    lt = str(getattr(li, "listing_type", "") or "").lower()
    if not ("tax" in lt or raw.get("tax_owed") or raw.get("two_year_delinquent")):
        return
    s["tax"] += 1
    y = _year_of(li)
    if y:
        s["with_year"] += 1
    to = raw.get("tax_owed") or {}
    if isinstance(to, dict) and (to.get("amount") or to.get("balance")):
        s["with_amount"] += 1


def _foot_stats_update(s, li, in_scope, y) -> None:
    if not y:
        return
    foot = bool(getattr(li, "county", None)) and in_scope(li.county, li.state)
    if not foot:
        return
    age = NOW_YEAR - y
    if age >= 2:
        s["foot_2yr"] += 1
    if age >= 3:
        s["foot_3yr"] += 1


def _county_key(rec: dict) -> tuple[str, str]:
    return ((rec.get("state") or "").strip().upper() or "??",
            (rec.get("county") or "").strip() or "??")


def _board_rows():
    """(row id, stored key, row) for every board row. On a database board each row keeps its
    id, so a row on a shared key can still be saved (patch_identity.save_by_key_or_id). On a
    file board there are no ids: (None, computed key, row)."""
    from foreclosure_scraper import board_db
    if board_db.routes(DOCS):
        from foreclosure_scraper.web_artifact import LAZY_DETAIL_KEYS
        for lid, key, rec in board_db.iter_records_with_ids():
            raw = rec.get("raw")
            if isinstance(raw, dict):        # the same rows iter_board_rows() would yield
                for k in LAZY_DETAIL_KEYS:
                    raw.pop(k, None)
            yield lid, key, rec
    else:
        from foreclosure_scraper.board_stream import iter_board_rows
        for rec in iter_board_rows(DOCS / "listings.json.gz"):
            yield None, _row_key(rec), rec


def _json_same(a, b) -> bool:
    """Equal as saved: a tuple and the list it was read back as are the same value."""
    return json.loads(json.dumps(a, default=str)) == json.loads(json.dumps(b, default=str))


#: what a county bill lookup or a verifier writes on tax_owed and a list row cannot
_HISTORY_FIELDS = ("status", "year", "years", "years_delinquent", "delinquent_years")


def _loses_history(old, new) -> bool:
    """True when saving `new` over `old` would drop a lookup's answer (this pass fills, it
    does not take back). Dry run on the Mac board 2026-12-28: a Greenville county bill lookup
    saying 0 years delinquent would have been replaced by the unpaid-tax map layer's block."""
    if not isinstance(old, dict):
        return False
    return any(old.get(f) not in (None, "", []) and (new or {}).get(f) in (None, "", [])
               for f in _HISTORY_FIELDS)


def _county_cleared(li) -> bool:
    """True when the county's own site says this row's debt is paid (stale) or was never owed
    (refuted). tax_binding.restore_verified_tax took the balance off such a row; enrich_tax_owed
    reads the old list block again and would put it back. The stored note counts even past its
    check's TTL: a list line is not newer evidence."""
    from foreclosure_scraper.tax_binding import decisive_tax_record, verified_checks_row
    raw = li.raw if isinstance(getattr(li, "raw", None), dict) else {}
    note = raw.get("tax_county_check")
    if isinstance(note, dict) and note.get("verdict") in ("stale", "refuted"):
        return True
    rec = decisive_tax_record(raw)
    if rec is None or rec.get("verdict") == "confirmed":
        return False
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    return verified_checks_row(li, ev)


def _hold_reason(old, new, *, cleared: bool, allow_loss: bool) -> Optional[str]:
    """Why the rebuilt tax_owed `new` must not be saved over `old`, or None to save it.
    `cleared`: a county check cleared this row or another row of its parcel."""
    from foreclosure_scraper.tax_binding import VERIFIED_SOURCE, _PROPERTY_OWED_KINDS
    if cleared:
        return "county_cleared"
    if isinstance(old, dict):
        if old.get("basis") == VERIFIED_SOURCE:
            return "county_verified"
        if str(old.get("source") or "").endswith("_webtaxpay") \
                and (new or {}).get("source") != old.get("source"):
            return "county_lookup"      # the county site's own screen, not a published list line
        if old.get("kind") not in _PROPERTY_OWED_KINDS and (new or {}).get("kind") != old.get("kind"):
            return "other_lien"         # e.g. a state tax lien relabelled delinquent_tax
    if not allow_loss and _loses_history(old, new):
        return "history"
    # never, --allow-loss or not: the stored figure is not replaced by a smaller one
    if _lowers(old, new, "years_delinquent"):
        return "fewer_years"
    if _lowers(old, new, "balance"):
        return "lower_balance"
    return None


def _number(v) -> Optional[float]:
    try:
        return None if isinstance(v, bool) or v in (None, "") else float(str(v).replace(",", "").lstrip("$"))
    except ValueError:
        return None


def _lowers(old, new, field: str) -> bool:
    """True when `new` states less than `old` for `field`, or no longer states it at all."""
    if not isinstance(old, dict):
        return False
    was = _number(old.get(field))
    if was is None or was <= 0:
        return False
    now = _number((new or {}).get(field))
    return now is None or now < was - 0.005


_HOLD_TEXT = {
    "county_cleared": "county check says stale or refuted (row or its parcel)",
    "county_verified": "stored balance is county-site verified",
    "county_lookup": "stored balance is a county site lookup",
    "other_lien": "stored balance is another kind of lien",
    "history": "would drop a stored year, status or year list",
    "fewer_years": "would lower years_delinquent",
    "lower_balance": "would lower the balance",
    "changed_since_read": "another writer changed the row during the pass",
}


def _stored_tax_owed(ids) -> dict:
    """{row id: (dedupe_key, tax_owed)} as the database holds them now."""
    from foreclosure_scraper import board_db
    conn = board_db.connect()
    with board_db.closing(conn):
        shared = board_db._Shared(conn)
        out = {}
        for lid in ids:
            row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?",
                               (lid,)).fetchone()
            if row:
                raw = shared.inflate(json.loads(row[1]), row[2]).get("raw") or {}
                out[lid] = (row[0], raw.get("tax_owed"))
    return out


def _write_undo(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for r in records:
            fh.write(json.dumps(r, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def undo(path: str, *, dry_run: bool) -> int:
    """Put back the tax_owed an apply run replaced, on rows that still hold what it wrote."""
    from foreclosure_scraper import board_db
    from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows, patch_rows_by_id
    with open(path) as fh:
        records = [json.loads(line) for line in fh if line.strip()]
    lock = contextlib.nullcontext() if dry_run else board_lock(
        REPO, owner="backfill_tax_aging", wait=3600, poll=10)
    changed = 0
    with lock:
        if board_db.routes(DOCS):
            now = _stored_tax_owed(r["id"] for r in records)
            patches = {}
            for r in records:
                key, cur = now.get(r["id"], (None, None))
                if key != r["key"] or cur is None or not _json_same(cur, r["after"]):
                    changed += 1
                    continue
                before = board_db.DELETE_RAW_FIELD if r["before"] is None else r["before"]
                patches[r["id"]] = {"_expect_key": key, "raw": {"tax_owed": before}}
            restored = 0 if dry_run else patch_rows_by_id(
                patches, {"backfill_tax_aging_undo": f"n={len(patches)}"}, DOCS)["applied"]
        else:   # a file board has no row ids, and its patches cannot remove a key (None instead)
            patches = {r["key"]: {"raw": {"tax_owed": r["before"]}} for r in records}
            restored = 0 if dry_run else patch_existing_rows(
                patches, {"backfill_tax_aging_undo": f"n={len(patches)}"}, docs_dir=DOCS)["applied"]
    print(f"undo file rows: {len(records):,} | to restore: {len(patches):,} | changed since, "
          f"left alone: {changed:,} | restored: {restored:,}" + (" (--dry-run)" if dry_run else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-loss", action="store_true",
                    help="also save a rebuilt tax_owed that drops a year, status or year list "
                         "the stored one has (held back otherwise). County-checked and "
                         "other-lien holds always apply")
    ap.add_argument("--rest-hours", type=float, default=12.0,
                    help="after a pass that staged no patch, later runs exit at once for this "
                         "many hours (0 = never rest). This pass only re-derives fields from "
                         "data already on the board, so nothing changes until other lanes add "
                         "tax data.")
    ap.add_argument("--undo", metavar="FILE",
                    help="restore what an apply run replaced (with --dry-run: only count)")
    args = ap.parse_args()
    if args.undo:
        return undo(args.undo, dry_run=args.dry_run)

    from foreclosure_scraper.patch_identity import mark_idle, resting
    idle_marker = REPO / "logs" / "backfill_tax_aging.idle"
    if not args.dry_run and args.rest_hours > 0 and resting(idle_marker, args.rest_hours):
        print(f"resting: the last pass staged no patch ({idle_marker.name})")
        return 0

    from foreclosure_scraper import board_db
    from foreclosure_scraper.patch_identity import save_by_key_or_id
    from foreclosure_scraper.enrichment_tax_owed import (
        _county_county_key, _cross_ref_key_ok, enrich_tax_owed)
    from foreclosure_scraper.config import in_scope
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows

    # wait=3600/poll=10 matches backfill_gis_attrs_boardwide.py's own convention -- without an
    # explicit wait, board_lock()'s default (wait=0.0) raises BoardLockBusy immediately instead
    # of queuing behind a concurrently-running writer.
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_tax_aging", wait=3600, poll=10)

    with lock:
        with tempfile.TemporaryDirectory(prefix="backfill_tax_aging_") as tmpdir:
            tmp = Path(tmpdir)
            # Pass A: one streaming read, fan out into per-county JSONL files. Bounded memory:
            # at most a handful of open file handles' worth of OS buffering, never the whole board.
            handles: dict[tuple[str, str], "object"] = {}
            total_rows = 0
            files: dict[tuple[str, str], Path] = {}
            counties_seen: set[tuple[str, str]] = set()
            # No upfront filter here: enrich_tax_owed()'s own _extract_via() scans ~20 different
            # named raw blocks (enrichment_tax_owed._SOURCES) for a balance, none of which require
            # listing_type to already say "tax" or raw['tax_owed']/raw['two_year_delinquent'] to
            # already exist (those are this function's OWN output) -- filtering here on that
            # narrower condition, as _stats()'s REPORTING-only filter does, would silently drop
            # real candidates the original whole-board call never missed. Every row goes to its
            # county file; the cost is disk, not memory, and disk is not the scarce resource here
            # (135GB+ free on this VM vs. the 18GB+ single-process RSS that forced an emergency
            # kill under the whole-board-in-RAM approach).
            # How many board rows carry each dedupe_key(), counted over the WHOLE board. The
            # collision guard below used to count per county, on the stated assumption that a
            # key always includes the county. addr:<street>|<zip>, url:<page> and case: keys do
            # not: two rows in different county buckets can share one. patch_existing_rows()
            # then either refused the patch every pass (url: keys, unsafe identity) or wrote one
            # row's tax_owed onto both rows, and the next pass wrote the other row's back
            # (VM3 2026-12-21: the same 4 patches staged on 187 passes in a row).
            board_key_counts: collections.Counter = collections.Counter()
            try:
                for lid, key, rec in _board_rows():
                    total_rows += 1
                    if key is not None:
                        board_key_counts[key] += 1
                    raw = rec.get("raw")
                    if not isinstance(raw, dict):
                        continue
                    ck = _county_key(rec)
                    counties_seen.add(ck)
                    fh = handles.get(ck)
                    if fh is None:
                        # numbered, not named after the county: on a case-insensitive
                        # disk "McDowell" and "Mcdowell" would share (and corrupt) one file
                        files[ck] = tmp / f"{len(files)}.jsonl"
                        fh = open(files[ck], "w")
                        handles[ck] = fh
                    fh.write(json.dumps({"_id": lid, "_key": key,
                                         **{k: rec.get(k) for k in _LIGHT_FIELDS}},
                                        default=str) + "\n")
            finally:
                for fh in handles.values():
                    fh.close()

            print(f"board {total_rows:,} rows scanned | "
                  f"{sum(1 for _ in tmp.glob('*.jsonl')):,} counties carry a tax-ish row")

            # Pass B: one county at a time. enrich_tax_owed()'s own cross-reference index is
            # (state, county, parcel)-keyed, so this is lossless vs. a single whole-board pass.
            before = collections.Counter()
            after = collections.Counter()
            patches: dict[str, dict] = {}
            collisions = 0
            applied_total = 0
            routed = board_db.routes(DOCS)
            staged = 0
            held: collections.Counter = collections.Counter()   # by _hold_reason()
            again = 0                            # dry run: would still change on a second pass
            undo_path = UNDO_DIR / f"backfill_tax_aging_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
            old_by_id: dict = {}                 # row id (file board: key) -> tax_owed replaced
            id_buffer: list[tuple[int, str, dict]] = []
            items_buffer: list[tuple[str, dict]] = []

            def _flush(force: bool = False):
                nonlocal applied_total, items_buffer, id_buffer
                if args.dry_run:
                    items_buffer = []
                    id_buffer = []
                    return
                if len(id_buffer) >= CHECKPOINT_EVERY or (force and id_buffer):
                    # another writer may have changed a row since it was read: the holds
                    # were decided on the old value, so such a row is left for the next pass
                    now = _stored_tax_owed(lid for lid, _, _ in id_buffer)
                    fresh = [(lid, key, p) for lid, key, p in id_buffer
                             if lid in now and _json_same(now[lid][1], old_by_id[lid])]
                    held["changed_since_read"] += len(id_buffer) - len(fresh)
                    id_buffer = fresh
                    _write_undo(undo_path, [
                        {"id": lid, "key": key, "before": old_by_id[lid],
                         "after": p["raw"]["tax_owed"]} for lid, key, p in id_buffer])
                    stats = save_by_key_or_id(
                        id_buffer, {"backfill_tax_aging": f"n={len(id_buffer)}"}, DOCS)
                    applied_total += stats["applied"]
                    print(f"  [checkpoint] saved {stats['applied_by_key']}/{stats['by_key']} "
                          f"by key, {stats['applied_by_id']}/{stats['by_id']} by row id",
                          flush=True)
                    id_buffer = []
                if len(items_buffer) >= CHECKPOINT_EVERY or (force and items_buffer):
                    chunk = dict(items_buffer)
                    _write_undo(undo_path, [
                        {"id": None, "key": key, "before": old_by_id[key],
                         "after": p["raw"]["tax_owed"]} for key, p in chunk.items()])
                    stats = patch_existing_rows(
                        chunk, {"backfill_tax_aging": f"n={len(chunk)}"}, docs_dir=DOCS)
                    applied_total += stats["applied"]
                    print(f"  [checkpoint] patched {stats['applied']}/{len(chunk)} "
                          f"(existing board: {stats['existing']:,}, "
                          f"not_found: {stats['not_found']}, "
                          f"duplicate_key_matches: {stats['duplicate_key_matches']})", flush=True)
                    items_buffer = []

            for ck in sorted(counties_seen):
                path = files[ck]
                recs = [json.loads(line) for line in path.open()]
                board = []
                keys = []
                before_tax_owed = []
                ids = [rec.get("_id") for rec in recs]
                for rec in recs:
                    li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
                    board.append(li)
                    keys.append(rec.get("_key"))
                    to = li.raw.get("tax_owed") if isinstance(li.raw, dict) else None
                    before_tax_owed.append(dict(to) if isinstance(to, dict) else None)

                # BEFORE stats, including footprint -- must run before enrich_tax_owed() mutates
                # li.raw['tax_owed'] in place, since this is the only point li's own _year_of()
                # reflects the pre-enrichment value.
                for li in board:
                    _stats_update(before, li)
                    _foot_stats_update(before, li, in_scope, _year_of(li))

                # Read before enrich_tax_owed(): which rows a county check cleared, and their
                # parcels (a cross reference or a twin row would bring the same debt back).
                cleared = [_county_cleared(li) for li in board]
                cleared_parcels = {_county_county_key(li) for li, c in zip(board, cleared) if c}
                cleared_parcels = {k for k in cleared_parcels if _cross_ref_key_ok(k[2])}

                enrich_tax_owed(board)

                held_rows: set[int] = set()
                for i, (li, b4_to) in enumerate(zip(board, before_tax_owed)):
                    new_to = li.raw.get("tax_owed") if isinstance(li.raw, dict) else None
                    if not new_to or _json_same(new_to, b4_to):
                        continue
                    why = _hold_reason(
                        b4_to, new_to, allow_loss=args.allow_loss,
                        cleared=cleared[i] or _county_county_key(li) in cleared_parcels)
                    if why:
                        held[why] += 1
                        held_rows.add(i)

                for i, li in enumerate(board):
                    # a held row stays as it is on the board, and is counted that way; so does
                    # one the pass took tax_owed off in memory (no removal is ever saved)
                    kept = li
                    if i in held_rows or (before_tax_owed[i] is not None
                                          and not li.raw.get("tax_owed")):
                        raw = {k: v for k, v in li.raw.items() if k != "tax_owed"}
                        if before_tax_owed[i] is not None:
                            raw["tax_owed"] = before_tax_owed[i]
                        kept = Listing.model_construct(
                            **{**{k: getattr(li, k, None) for k in _LIGHT_FIELDS}, "raw": raw})
                    _stats_update(after, kept)
                    _foot_stats_update(after, kept, in_scope, _year_of(kept))

                for i, (lid, li, key, b4_to) in enumerate(zip(ids, board, keys, before_tax_owed)):
                    new_to = li.raw.get("tax_owed") if isinstance(li.raw, dict) else None
                    if not new_to or _json_same(new_to, b4_to):
                        continue
                    if key is None or i in held_rows:
                        continue
                    shared = board_key_counts[key] > 1
                    if routed:
                        staged += 1
                        collisions += shared
                        old_by_id[lid] = b4_to
                        id_buffer.append((lid, key, {"raw": {"tax_owed": new_to}}))
                        continue
                    if shared:
                        collisions += 1
                        continue
                    staged += 1
                    old_by_id[key] = b4_to
                    patches[key] = {"raw": {"tax_owed": new_to}}
                    items_buffer.append((key, {"raw": {"tax_owed": new_to}}))
                if args.dry_run:
                    again_before = [dict(li.raw["tax_owed"]) if isinstance(li.raw.get("tax_owed"), dict)
                                    else None for li in board]
                    enrich_tax_owed(board)
                    again += sum(1 for i, (li, b) in enumerate(zip(board, again_before))
                                 if i not in held_rows and li.raw.get("tax_owed")
                                 and not _json_same(li.raw["tax_owed"], b))
                _flush()

            print(f"  BEFORE  year {before['with_year']:,} "
                  f"({before['with_year']/max(before['tax'],1)*100:.1f}%)  "
                  f"amount {before['with_amount']:,}  "
                  f"| in-footprint 2yr+ {before['foot_2yr']:,}  3yr+ {before['foot_3yr']:,}")
            print(f"  AFTER   year {after['with_year']:,} "
                  f"({after['with_year']/max(after['tax'],1)*100:.1f}%)  "
                  f"amount {after['with_amount']:,}  "
                  f"| in-footprint 2yr+ {after['foot_2yr']:,}  3yr+ {after['foot_3yr']:,}")
            print(f"\n  >>> year  +{after['with_year']-before['with_year']:,}")
            print(f"  >>> the operative filter (in-footprint, 2yr+): "
                  f"{before['foot_2yr']:,} -> {after['foot_2yr']:,}")

            how = (f"of them on a shared key, saved by row id: {collisions:,}" if routed
                   else f"dropped as dedupe_key collisions: {collisions:,}")
            if args.dry_run:
                print(f"\npatches to stage: {staged:,} ({how})")
                print(f"held back: {sum(held.values()):,}")
                for why, n in held.most_common():
                    print(f"  {_HOLD_TEXT[why]}: {n:,}")
                print(f"rows a second pass would still change after that: {again:,}")
                print("--dry-run: nothing written")
                return 0

            _flush(force=True)
            print(f"\npatches staged: {staged:,} ({how}) | applied: {applied_total:,}"
                  f" | held back: {sum(held.values()):,} {dict(held)}")
            if undo_path.exists():
                print(f"undo: python scripts/backfill_tax_aging.py --undo {undo_path}")
            mark_idle(idle_marker, idle=not applied_total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
