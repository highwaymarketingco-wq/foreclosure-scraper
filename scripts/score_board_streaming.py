#!/usr/bin/env python3
"""Score the board without the full pipeline: attach the verification verdicts and run the real
scorer, one batch of whole parcel groups at a time, and write the result through the routed
patch path. Dry run unless --apply; --sample-rows scores a random sample of parcel groups.

WHY: only the full pipeline scores every row, and it has not run since October. Rows landed
since then have no raw['distress_stack'] (no tier on the dashboard, hidden by its Distress
filters), and verdicts in the ledgers reach a row only when verification.apply runs.

HOW (board database only; the board is never loaded):
  1. one light SQL pass reads id, state, county, parcel id, key and street address of every
     row: enough to form the scorer's parcel groups (distress_score._parcel_key) and the
     board-wide set of over-shared parcel keys (dedupe.suspicious_parcel_keys);
  2. groups are taken in batches of about --batch-rows rows; each batch's full records are read
     by id, verdicts are attached (verification.apply.apply_verification) and the batch is
     scored by distress_score.score_board with the board-wide over-shared set, so every group
     gets exactly what a whole-board pass would give it;
     A tax debt the county's own site confirmed is put on the row first
     (tax_binding.restore_verified_tax, as the pipeline does between the verdicts and the scorer);
  3. rows whose stack, verdict list or county-checked tax fields changed are patched by key in that batch, under the board
     lock, after their old values are appended to an undo file. Every score written carries
     one added field, distress_stack.scored_on (the day it was computed); a row whose score is
     confirmed unchanged gets only that date, so the next staleness check can read it.

LIMITS, counted in the output:
  * price_cut needs the previous run's snapshot, which a scoring-only pass does not have, so
    MLS rows cannot gain or keep that one signal here.
  * the patch path addresses rows by key. Rows that share a key are patched together, which is
    right when they get the same result (a parcel's rows share one stack) and is refused here
    when they do not.
  * a stored score is kept, and the row counted as held, when the new score would bring back a
    signal that an expired 'stale' or 'refuted' verdict governs (the row needs a re-check).
  * a stored score is also kept when the row would reach WARM or HOT only because of a
    name-only prison or jail match (scored again without it, it lands lower): the owner has
    not decided whether such a match may score.
  * a row is not newly promoted to HOT when it, or another row on its parcel, has its tax found paid, the tax owed is under $100, it is a
    state registry lien joined by name, or a name-only prison match is among its signals.
  * a parcel whose rows are all sold has its stack removed by the scorer; a patch cannot delete
    a key, so those rows are left alone and counted.

    python scripts/score_board_streaming.py --sample-rows 5000            # dry run on a sample
    python scripts/score_board_streaming.py --sample-rows 5000 --apply    # write the sample

--refresh-equity recomputes raw['equity'] before scoring, as the pipeline does (needed after a
change to the equity engine); it requires --by-id. A dry run opens the database read-only.
--docs-dir names the docs/ directory the database was imported from, when this checkout is not it.
--restore UNDO.jsonl puts an undo file back (dry run unless --apply), by row id and dedupe_key.
"""
from __future__ import annotations

import argparse
import copy
import os
import json
import random
import re
import resource
import shutil
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.dedupe import _norm_addr  # noqa: E402
from foreclosure_scraper.enrichment_board_quality import _stale_reason  # noqa: E402
from foreclosure_scraper.distress_score import _PARCEL_JUNK, ScoreBoardError, _mls_fields, score_board  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402
from foreclosure_scraper.enrichment_equity import enrich_equity  # noqa: E402
from foreclosure_scraper.tax_binding import restore_verified_tax  # noqa: E402
from foreclosure_scraper.verification.apply import apply_verification  # noqa: E402
from foreclosure_scraper.verification.core import row_keys  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_existing_rows, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
#: the one field this pass adds to a stored score: the day it was computed (YYYY-MM-DD)
SCORED_ON = "scored_on"
#: every raw key tax_binding.restore_verified_tax sets or removes
TAX_RESTORE_KEYS = ("tax_owed", "tax_aging_surfaced", "tax_aging_high", "tax_big_old",
                    "tax_not_yet_late", "two_year_delinquent", "amount_owed", "tax_county_check")


def restore_county_tax(lis, c: Counter) -> dict:
    """Run restore_verified_tax on the batch. {id(listing): (raw update, old values)} for the rows
    it changed; a key it removed is updated to board_db.DELETE_RAW_FIELD."""
    before = {id(li): {k: copy.deepcopy(li.raw[k]) for k in TAX_RESTORE_KEYS if k in li.raw} for li in lis}
    for k, n in restore_verified_tax(lis).items():
        if n:
            c[f"county tax check: {k}"] += n
    out = {}
    for li in lis:
        old = before[id(li)]
        upd, was = {}, {}
        for k in TAX_RESTORE_KEYS:
            if k in li.raw and (k not in old or old[k] != li.raw[k]):
                upd[k], was[k] = li.raw[k], old.get(k)
            elif k in old and k not in li.raw:
                upd[k], was[k] = board_db.DELETE_RAW_FIELD, old[k]
        if upd:
            out[id(li)] = (upd, was)
    return out


def core(stack):
    """A stack without the scored-on date, for comparing one score with another."""
    if not isinstance(stack, dict):
        return stack
    return {k: v for k, v in stack.items() if k != SCORED_ON}


def held_reason(old_ds, new_ds, verification, today: date):
    """Why this pass must NOT replace a stored score, or None.

    Found by reading moved rows after the first whole-board run (VM3, 2026-12-22):
      * price_cut: the stored score has it and the new one cannot (no previous snapshot here),
        so writing would delete a real signal;
      * expired verdict: the row has a 'stale' or 'refuted' verdict (bill paid, claim wrong)
        whose life has run out without a re-check, and the new score brings back a signal that
        verdict governs. Time passing does not un-pay a bill; the row needs a re-check, not a
        tier."""
    if not isinstance(old_ds, dict) or not isinstance(new_ds, dict):
        return None
    if new_ds.get("owner_sold") and new_ds.get("lane") != "foreclosure":
        return None      # the owner sold: no stored tier is kept for a property off the lead list
    if new_ds.get("unscored_category"):
        return None      # an owner-decided non-lead keeps no stored score
    old_s, new_s = set(old_ds.get("signals") or []), set(new_ds.get("signals") or [])
    # A row marked not a lead (raw.not_a_lead_reason: a for-sale listing, a bank-owned listing, a
    # mislabelled case) gets nothing from the scorer by decision, so there is no price-cut signal
    # to protect. Until 2026-12-23 this hold kept 89 such rows scored (4 HOT, 85 WARM).
    not_a_lead = any(str(h).startswith("not_a_lead:") for h in (new_ds.get("held_signals") or []))
    if "price_cut" in old_s - new_s and not not_a_lead:
        return "would lose a price-cut signal this pass cannot compute"
    back = new_s - old_s
    if back:
        day = today.isoformat()
        for r in verification or []:
            if not isinstance(r, dict) or r.get("verdict") not in ("stale", "refuted"):
                continue
            exp = str(r.get("expires_at") or "")[:10]
            if exp and exp < day and back & {str(g).split(":")[0] for g in (r.get("governs") or [])}:
                return "a paid or refuted verdict expired without a re-check"
    return None


_RANK = {None: 0, "none": 0, "COLD": 1, "WARM": 2, "HOT": 3}
NAME_ONLY_HOLD = "tier depends on a name-only prison or jail match (owner decision pending)"


def name_only_match(li) -> bool:
    """Does the row's incarceration flag rest on first and last name only (the block's own label)?"""
    inc = (li.raw or {}).get("incarceration")
    return isinstance(inc, dict) and str(inc.get("confidence") or "") == "name_only_low"


def tiers_without_name_only(group, today: date, suspicious) -> dict:
    """{position in group: tier} when the group is scored again with every name-only prison or
    jail flag taken off. Used to see whether a row's tier DEPENDS on such a match."""
    copies = [li.model_copy(deep=True) for li in group]
    for li in copies:
        if name_only_match(li):
            li.raw.pop("incarceration", None)
            li.raw.pop("bop_federal", None)
    try:
        score_board(copies, previous_path=Path("/nonexistent/previous.json"), today=today, suspicious_keys=suspicious, leave_scored_sources=())
    except ScoreBoardError:
        pass
    return {i: ((li.raw or {}).get("distress_stack") or {}).get("tier") for i, li in enumerate(copies)}


def name_only_dependent(group, stored_tiers, today: date, suspicious) -> set:
    """Positions in `group` whose new tier is WARM or HOT, is above the stored tier, and would be
    lower without the name-only match."""
    cands = []
    for i, li in enumerate(group):
        ds = (li.raw or {}).get("distress_stack") or {}
        nt = ds.get("tier")
        if nt in ("WARM", "HOT") and _RANK[nt] > _RANK.get(stored_tiers[i], 0) \
                and "incarceration" in (ds.get("signals") or []) and any(name_only_match(x) for x in group):
            cands.append(i)
    if not cands:
        return set()
    without = tiers_without_name_only(group, today, suspicious)
    return {i for i in cands
            if _RANK.get(without.get(i), 0) < _RANK[(group[i].raw["distress_stack"]).get("tier")]}


HOT_HOLD = "not promoted to HOT: "


def hot_block_reasons(li, new_ds, today: date) -> list:
    """Why a row must not be newly promoted to HOT (HOT is what gets worked first). From reading
    all 81 rows the first whole-board run promoted on VM3 (2026-12-22): 25 stood, 56 did not."""
    raw = li.raw or {}
    sig = set((new_ds or {}).get("signals") or [])
    why = []
    tax_sig = sig & {"tax_lien", "tax_sale", "tax_lien_chronic"}
    tv = next((r.get("verdict") for r in raw.get("verification") or []
               if isinstance(r, dict) and r.get("signal") == "tax_lien"), None)
    if tax_sig and tv in ("stale", "refuted"):
        why.append("the county check found the tax paid or not owed")
    if "dew_lien" in str(li.source or ""):
        why.append("state registry lien joined to the parcel by name")
    # NOT a reason (corrected 2026-12-22 after reading the rows): `upset_bid.in_window: False`
    # with no deadline. The upset-bid scraper writes that when the county table lists the parcel
    # with no dates at all, so it means "no sale date published", not "window closed". A window
    # that really closed, and a sale date that really passed, are already taken out by the
    # scorer (_upset_open, _sale_status), and a tax-lien or REO row's sale_date is not a sale.
    bal = (raw.get("tax_owed") or {}).get("balance") if isinstance(raw.get("tax_owed"), dict) else None
    if tax_sig and isinstance(bal, (int, float)) and bal < 100 and tv != "confirmed":
        why.append("tax owed is under $100")
    return why


def route_writes(by_key: dict, per_key, in_batch, c, *, by_id: bool = False):
    """(patches by stored key, patches by row id, undo records) for one batch. `by_key` maps a
    stored dedupe_key to [(raw update, old raw, row id)].

    by_id=True sends every row by its database id (web_artifact.patch_rows_by_id), each with
    the key it was read under, so the patch guards of 2026-12-23 never come into play (they
    refuse a road-name or url: key on 2+ rows and any key on more than 3 rows) and every row
    that is not written is counted as stale or not found instead of skipped without a line.
    Without it a key shared by rows that get different results goes by id and the rest by key."""
    patches, id_patches, undo = {}, {}, []
    for key, items in by_key.items():
        if key is None:
            c["left alone: no key"] += len(items)
            continue
        if by_id:
            for u, old, lid_ in items:
                id_patches[lid_] = {"_expect_key": key, "raw": u}
                undo.append({"id": lid_, "key": key, "raw": old})
            c["written by row id (--by-id)"] += len(items)
            continue
        if any(v is board_db.DELETE_RAW_FIELD for u, _, _ in items for v in u.values()):
            # only the by-id patch can remove a raw key
            for u, old, lid_ in items:
                id_patches[lid_] = {"_expect_key": key, "raw": u}
                undo.append({"id": lid_, "key": key, "raw": old})
            c["a county tax check removes a field: written by row id"] += len(items)
            continue
        if per_key[key] > 1:
            same = all(u == items[0][0] for u, _, _ in items)
            if not (same and len(items) == per_key[key] == in_batch[key]):
                # one row at a time, by database id (web_artifact.patch_rows_by_id, 2026-12-22)
                for u, old, lid_ in items:
                    id_patches[lid_] = {"_expect_key": key, "raw": u}
                    undo.append({"id": lid_, "key": key, "raw": old})
                c["shares a key with rows that get a different result: written by row id"] += len(items)
                continue
            c["patched together with the rows sharing their key"] += len(items)
        patches[key] = {"raw": items[0][0]}
        undo.extend({"key": key, "raw": old, "id": lid_} for _, old, lid_ in items)
    return patches, id_patches, undo


def open_board(write: bool):
    """The board database; read-only (no pragma, no schema statement) unless `write`."""
    if write:
        return board_db.connect()
    return sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)


def refresh_equity(lis, c: Counter) -> dict:
    """Run enrich_equity row by row. {id(listing): (raw update, old values)} for changed blocks."""
    out = {}
    for li in lis:
        old = copy.deepcopy(li.raw.get("equity"))
        try:
            enrich_equity([li])
        except Exception:  # noqa: BLE001 - counted; the stored block stays
            c["equity refresh failed: stored block kept"] += 1
            if old is not None:
                li.raw["equity"] = old
            continue
        new = li.raw.get("equity")
        if new != old:
            out[id(li)] = ({"equity": board_db.DELETE_RAW_FIELD if new is None else new}, {"equity": old})
    return out


def restore(path: str, docs: Path, apply: bool) -> int:
    """Put an undo file's old values back, by row id, refusing a row whose dedupe_key differs.
    The first line for an id is its value before the run."""
    first: dict = {}
    for line in open(path):
        u = json.loads(line)
        if u["id"] not in first:
            first[u["id"]] = u
        else:
            first[u["id"]]["raw"] = {**u["raw"], **first[u["id"]]["raw"]}
    patches = {lid: {"_expect_key": u["key"],
                     "raw": {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in u["raw"].items()}}
               for lid, u in first.items()}
    conn = open_board(False)
    print("rows in the undo file:", len(patches), "| checked:", dict(check_ids(patches, conn)))
    conn.close()
    if not apply:
        print("DRY RUN: nothing written.")
        return 0
    with board_lock(docs.parent, owner="score_board_streaming restore", wait=1800, poll=10):
        res = patch_rows_by_id(patches, {"score_board_streaming_restore": f"{len(patches)} ids"}, docs_dir=docs)
    print("restored:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    return 0


def check_ids(id_patches: dict, conn=None) -> Counter:
    """What patch_rows_by_id would find for these ids, read-only: the row is there and still has
    the key it was read under (ok), the id is gone (not found), or the key changed (stale)."""
    out = Counter()
    own = conn is None
    conn = conn or open_board(False)
    try:
        for lid, p in id_patches.items():
            row = conn.execute("SELECT dedupe_key FROM listings WHERE id=?", (lid,)).fetchone()
            if row is None:
                out["not found"] += 1
            elif row[0] != p.get("_expect_key"):
                out["stale: the key changed since the row was read"] += 1
            else:
                out["ok"] += 1
    finally:
        if own:
            conn.close()
    return out


def rss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024


def group_key(state, county, parcel):
    pid = _PARCEL_JUNK.sub("", str(parcel or "")).lower()
    if len(pid) >= 4 and any(ch.isdigit() for ch in pid) and set(pid) != {"0"}:
        c = re.sub(r"\s+county$", "", str(county or "").strip(), flags=re.I).lower() or "?"
        return f"p:{str(state or '').upper()}:{c}:{pid}"
    return None


#: OWNER DECISION 2026-12-24: heir-estate parcels stay as they are (WARM). A scoring pass leaves
#: this source's rows, and the other rows on their parcels, untouched unless --include-source
#: names the source; nobody has to remember an --exclude-source flag.
DEFAULT_EXCLUDED_SOURCES = ("counties_nc.nc_heir_estate_parcels",)


def excluded_sources(exclude=(), include=()) -> frozenset:
    """The sources a pass leaves out: the defaults not named by --include-source, plus --exclude-source."""
    return frozenset(set(DEFAULT_EXCLUDED_SOURCES) - set(include)) | frozenset(exclude)


def drop_held(groups, hold_ids):
    """(groups without any parcel group that holds a held row id, rows left out). A held row is
    left with its whole parcel, as a left-out source is: scoring its parcel-mates without it
    would score them on a different parcel than the one stored."""
    hold = set(hold_ids)
    if not hold:
        return groups, 0
    kept = [g for g in groups if hold.isdisjoint(g)]
    return kept, sum(len(g) for g in groups) - sum(len(g) for g in kept)


def plan(conn, min_addresses: int = 4, exclude_sources=(), skip_scored_on: str | None = None):
    """(groups: list of id lists, key_of: id -> dedupe key, rows_per_key, suspicious keys).
    skip_scored_on: leave out every group whose rows all carry this scored-on date (a resumed
    run then reads only what an interrupted run did not finish)."""
    addrs = defaultdict(set)
    rows = []
    dated = set()
    for lid, st, co, pid, key, addr, src, on in conn.execute(
            "SELECT id, state, county, parcel_id, dedupe_key, json_extract(doc,'$.street_address'), source, "
            "json_extract(doc,'$.raw.distress_stack.scored_on') FROM listings"):
        rows.append((lid, st, co, pid, key, src))
        if skip_scored_on and on == skip_scored_on:
            dated.add(lid)
        a = _norm_addr(addr)
        if a and key:
            addrs[key].add(a)
    suspicious = frozenset(k for k, v in addrs.items() if k.startswith("parcel:") and len(v) >= min_addresses)
    del addrs
    by_group, groups, key_of, per_key = defaultdict(list), [], {}, Counter()
    skip_groups, skipped = set(), 0
    for lid, st, co, pid, key, src in rows:
        key_of[lid] = key
        per_key[key] += 1
        g = None if key in suspicious else group_key(st, co, pid)
        if src in exclude_sources:           # the row and everything on its parcel is left out
            skipped += 1
            if g:
                skip_groups.add(g)
            continue
        if g:
            by_group[g].append(lid)
        else:
            groups.append([lid])
    groups.extend(v for g, v in by_group.items() if g not in skip_groups)
    plan.already_scored = 0
    if skip_scored_on:
        n = sum(len(g) for g in groups)
        groups = [g for g in groups if not all(x in dated for x in g)]
        plan.already_scored = n - sum(len(g) for g in groups)
    plan.excluded_rows = skipped + sum(len(by_group[g]) for g in skip_groups if g in by_group)
    return groups, key_of, per_key, suspicious


def hydrate(d: dict):
    fields = {k: v for k, v in d.items() if k in Listing.model_fields}
    for ef, enum in (("listing_type", ListingType), ("property_kind", PropertyKind)):
        if isinstance(fields.get(ef), str):
            try:
                fields[ef] = enum(fields[ef])
            except ValueError:
                fields.pop(ef, None)
    try:
        li = Listing.model_validate(fields)
    except Exception:  # noqa: BLE001
        return None
    li.raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
    return li


def read_batch(conn, shared, ids):
    out = []
    for i in range(0, len(ids), 800):
        part = ids[i:i + 800]
        q = "SELECT id, doc, shared_refs FROM listings WHERE id IN (%s)" % ",".join("?" * len(part))
        for lid, doc, refs in conn.execute(q, part):
            out.append((lid, shared.inflate(json.loads(doc), refs)))
    return out


def ledger_newest(directory: Path) -> tuple[int, str]:
    """(records, newest verdict time) across every signal ledger in `directory`."""
    n, newest = 0, ""
    for f in sorted(Path(directory).glob("*/[0-9]*.json")) + sorted(Path(directory).glob("*.json")):
        try:
            rows = json.loads(f.read_text()).get("rows") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for rec in rows.values():
            if not isinstance(rec, dict):
                continue
            n += 1
            at = str(((rec.get("latest") or {}).get("checked_at")) or "")
            newest = max(newest, at)
    return n, newest


def ledger_by_signal(directory: Path) -> dict:
    """{signal: records} so a signal with no ledger here (vacant_lot on a VM copy) shows as missing."""
    out: Counter = Counter()
    for f in sorted(Path(directory).glob("*/[0-9]*.json")) + sorted(Path(directory).glob("*.json")):
        signal = f.parent.name if f.parent != Path(directory) else f.stem
        try:
            out[signal] += len(json.loads(f.read_text()).get("rows") or {})
        except (OSError, ValueError, AttributeError):
            continue
    return dict(sorted(out.items()))


def board_newest_verdict(conn) -> str:
    """The newest checked_at among the verdicts stored on the board's rows."""
    row = conn.execute("SELECT max(json_extract(v.value, '$.checked_at')) FROM listings, "
                       "json_each(listings.doc, '$.raw.verification') AS v").fetchone()
    return str(row[0] or "")


def ledger_is_stale(ledger_at: str, board_at: str, max_lag_days: float = 1.0) -> bool:
    """True when the ledger's newest verdict is more than max_lag_days older than the newest
    verdict already on the board: this copy of the ledger is behind the board it would score."""
    def _t(s):
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    a, b = _t(ledger_at), _t(board_at)
    if b is None:
        return False
    return a is None or (b - a).total_seconds() > max_lag_days * 86400


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--sample-rows", type=int, default=0, help="score about this many rows (random parcel groups)")
    ap.add_argument("--batch-rows", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=20261222)
    ap.add_argument("--as-of", default="")
    ap.add_argument("--no-verification", action="store_true")
    ap.add_argument("--whole-board", action="store_true", help="allow --apply without a sample size")
    ap.add_argument("--moves-out", default="", help="write every row whose tier changed, and every HOT row, here (JSON lines)")
    ap.add_argument("--held-out", default="", help="write every held row here (JSON lines), e.g. to queue re-checks")
    ap.add_argument("--ledger-dir", default="", help="verification ledger directory (default: docs/handoff/verification of this checkout)")
    ap.add_argument("--allow-stale-ledger", action="store_true", help="run although the ledger is more than a day behind the board's newest verdict")
    ap.add_argument("--by-id", action="store_true",
                    help="write every row by its database id, never by key (see route_writes)")
    ap.add_argument("--resume", action="store_true",
                    help="skip parcels whose rows were all scored today (continue an interrupted run)")
    ap.add_argument("--stop-at-minute", type=int, default=-1,
                    help="stop before a batch once the clock's minute reaches this (keeps clear of an hourly export)")
    ap.add_argument("--pause-until-minute", type=int, default=-1,
                    help="with --stop-at-minute: sleep from that minute until this one of the next hour, then go on")
    ap.add_argument("--min-free-gb", type=float, default=0.0, help="stop before a batch if the database's disk has less free")
    ap.add_argument("--exclude-source", action="append", default=[], help="leave rows of this source out (repeatable)")
    ap.add_argument("--include-source", action="append", default=[],
                    help="score a source that is left out by default (" + ", ".join(DEFAULT_EXCLUDED_SOURCES) + "); repeatable")
    ap.add_argument("--hold-ids", default="", help="JSON list of row ids to leave out, each with the other rows on its parcel")
    ap.add_argument("--only-ids", default="", help="JSON list of row ids: score only the parcel groups holding one")
    ap.add_argument("--refresh-equity", action="store_true", help="recompute raw['equity'] before scoring (needs --by-id)")
    ap.add_argument("--docs-dir", default="", help="the docs/ directory the board database was imported from")
    ap.add_argument("--restore", default="", help="put back the old values in this undo file (dry run unless --apply)")
    args = ap.parse_args(argv)
    docs = Path(args.docs_dir).resolve() if args.docs_dir else REPO / "docs"
    if args.restore:
        return restore(args.restore, docs, args.apply)
    if args.refresh_equity and not args.by_id:
        print("REFUSED: --refresh-equity needs --by-id (every row checked against the key it was read under).")
        return 2
    # The ledger is named explicitly, never found relative to the scorer's own code: on
    # 2026-12-23 a run from a git worktree read that worktree's 2-day-old copy and gave 713
    # rows back a tax signal their paid verdicts had removed.
    ledger_dir_ = Path(args.ledger_dir or os.environ.get("VERIFICATION_LEDGER_DIR") or REPO / "docs" / "handoff" / "verification").resolve()
    os.environ["VERIFICATION_LEDGER_DIR"] = str(ledger_dir_)
    sys.stdout.reconfigure(line_buffering=True)
    if not board_db.enabled():
        print("REFUSED: this pass reads the board database (BOARD_DB); it is not routed here.")
        return 2
    if args.apply and not (args.sample_rows or args.whole_board or args.only_ids):
        print("REFUSED: --apply needs --sample-rows N, --only-ids FILE or an explicit --whole-board.")
        return 2
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    t0 = time.time()
    if args.apply and not board_db.routes(docs):
        print(f"REFUSED: the board database is not the one imported from {docs}; pass --docs-dir.")
        return 2
    conn = open_board(args.apply)
    if not args.no_verification:
        n_led, led_at = ledger_newest(ledger_dir_)
        board_at = board_newest_verdict(conn)
        print(f"verification ledger: {ledger_dir_} | {n_led:,} records | newest verdict {led_at or 'none'} "
              f"| newest verdict on the board {board_at or 'none'}")
        print("ledger records by signal: " + ", ".join(f"{k} {v:,}" for k, v in ledger_by_signal(ledger_dir_).items()))
        if ledger_is_stale(led_at, board_at) and not args.allow_stale_ledger:
            print("REFUSED: this ledger is more than a day behind the newest verdict already on the board. "
                  "Point --ledger-dir at the current ledger, or pass --allow-stale-ledger.")
            return 2
    left_out = excluded_sources(args.exclude_source, args.include_source)
    groups, key_of, per_key, suspicious = plan(conn, exclude_sources=left_out,
                                               skip_scored_on=today.isoformat() if args.resume else None)
    if args.resume:
        print(f"left out by --resume (every row on the parcel already carries today's scored-on date): "
              f"{plan.already_scored:,} rows")
    if left_out:
        print(f"left out by source ({', '.join(sorted(left_out))}; with the other rows on their parcels): "
              f"{plan.excluded_rows:,} rows")
    if args.hold_ids:
        hold_ids = [int(x) for x in json.loads(Path(args.hold_ids).read_text())]
        groups, n_held = drop_held(groups, hold_ids)
        print(f"left out by --hold-ids ({len(hold_ids):,} row ids; with the other rows on their parcels): {n_held:,} rows")
    if args.only_ids:
        only = {int(x) for x in json.loads(Path(args.only_ids).read_text())}
        groups = [g for g in groups if not only.isdisjoint(g)]
        print(f"--only-ids: {len(only):,} row ids in {len(groups):,} parcel groups")
    total_rows = sum(len(g) for g in groups)
    t_plan = time.time() - t0
    print(f"plan: {total_rows:,} rows in {len(groups):,} parcel groups ({sum(1 for g in groups if len(g) > 1):,} with more "
          f"than one row), {len(suspicious):,} over-shared parcel keys; {t_plan:.0f}s, peak memory {rss_mb():,.0f} MB")
    if args.sample_rows:
        random.Random(args.seed).shuffle(groups)
        picked, n = [], 0
        for g in groups:
            if n >= args.sample_rows:
                break
            picked.append(g)
            n += len(g)
        groups = picked
    shared = board_db._Shared(conn)
    c: Counter = Counter()
    moves: Counter = Counter()
    rule_moves: Counter = Counter()
    undo_path = UNDO_DIR / f"score_board_streaming_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    moves_fh = open(args.moves_out, "w") if args.moves_out else None
    held_fh = open(args.held_out, "w") if args.held_out else None
    t_score = t_write = 0.0
    i = 0
    while i < len(groups):
        batch_ids, gid_of = [], {}
        while i < len(groups) and len(batch_ids) < args.batch_rows:
            batch_ids.extend(groups[i])
            for lid_ in groups[i]:
                gid_of[lid_] = i
            i += 1
        # --pause-until-minute: wait out the hourly export instead of stopping, so a board too
        # big to read inside one window still finishes (a re-run re-reads every row).
        while args.pause_until_minute >= 0 and args.stop_at_minute >= 0 and (
                time.gmtime().tm_min >= args.stop_at_minute or time.gmtime().tm_min < args.pause_until_minute):
            time.sleep(30)
        if args.pause_until_minute < 0 and args.stop_at_minute >= 0 and time.gmtime().tm_min >= args.stop_at_minute:
            print(f"STOPPED at minute {time.gmtime().tm_min} of the hour (--stop-at-minute {args.stop_at_minute}), before "
                  f"the hourly export. {c['rows read']:,} rows done; re-run to continue.")
            break
        if args.min_free_gb:
            free = shutil.disk_usage(str(board_db.db_path().parent)).free / 1e9
            if free < args.min_free_gb:
                print(f"STOPPED: {free:.1f} GB free on the database's disk, under the {args.min_free_gb} GB floor. "
                      f"{c['rows read']:,} rows done; re-run to continue (finished rows are skipped as unchanged).")
                break
        t1 = time.time()
        recs = read_batch(conn, shared, batch_ids)
        lis, before, cat_before = [], {}, {}
        for lid, rec in recs:
            li = hydrate(rec)
            if li is None:
                c["could not be read as a listing"] += 1
                continue
            raw = li.raw
            before[id(li)] = (lid, copy.deepcopy(raw.get("distress_stack")), copy.deepcopy(raw.get("verification")))
            cat_before[id(li)] = raw.get("board_category")
            lis.append(li)
        c["rows read"] += len(lis)
        c["MLS rows (price_cut cannot be computed here)"] += sum(1 for li in lis if _mls_fields(li))
        if not args.no_verification:
            v = apply_verification(lis)
            c["rows a verdict was attached to"] += int(v.get("rows") or 0)
        # before the scorer, as main.py does: the county's own answer decides the row's tax debt
        tax_changes = restore_county_tax(lis, c)
        equity_changes = refresh_equity(lis, c) if args.refresh_equity else {}
        try:
            score_board(lis, previous_path=Path("/nonexistent/previous.json"), today=today, suspicious_keys=suspicious, leave_scored_sources=())
        except ScoreBoardError as exc:
            c["parcel groups the scorer failed on (scored COLD)"] += len(getattr(exc, "failures", []) or [1])
        # The pipeline never publishes a HOT lead its source stopped listing or whose sale is
        # over: enrichment_board_quality downranks it to WARM after scoring. This pass skipped
        # that step, which is where most "new HOT" rows of the first runs came from (stored
        # WARM by that downrank, HOT again when re-scored). Same rule, same marker fields.
        for li in lis:
            ds = li.raw.get("distress_stack")
            if isinstance(ds, dict) and ds.get("tier") == "HOT":
                found = _stale_reason(li, li.raw, today)
                if found:
                    ds = copy.deepcopy(ds)
                    ds.update(tier="WARM", downranked_stale=True, downranked_reason=found[0])
                    li.raw["distress_stack"] = ds
                    c["HOT downranked to WARM as the pipeline does (source stopped listing it, or sale passed)"] += 1
        # (The third hold, "tier depends on a name-only prison or jail match", ended 2026-12-22:
        # the owner decided the rule and the scorer applies it, signal_freshness.
        # incarceration_held_reason, so such a match is no longer among the signals at all.)
        by_gid = defaultdict(list)
        for li in lis:
            by_gid[gid_of[before[id(li)][0]]].append(li)
        name_held = set()
        # HOT hold is judged per PARCEL: the doubt can sit on another row of the same parcel
        # (the upset-bid row, the tiny tax bill), and the tier is the parcel's. Found on VM1
        # 2026-12-22: 11 held rows had a sibling with no such field that was promoted anyway.
        hot_block = {}
        for grp in by_gid.values():
            first = next((b[0] for b in (hot_block_reasons(x, x.raw.get("distress_stack"), today) for x in grp) if b), None)
            if first:
                for x in grp:
                    hot_block[id(x)] = first
        c["rows on a parcel whose tax sale states no amount (scored as before, flagged)"] += sum(
            1 for li in lis if (li.raw.get("distress_stack") or {}).get("tax_sale_no_amount"))
        t_score += time.time() - t1

        by_key = defaultdict(list)
        for li in lis:
            lid, old_ds, old_ver = before[id(li)]
            new_ds, new_ver = li.raw.get("distress_stack"), li.raw.get("verification")
            ot = (old_ds or {}).get("tier") if isinstance(old_ds, dict) else None
            nt = (new_ds or {}).get("tier") if isinstance(new_ds, dict) else None
            # A held row keeps its stored score, so it is not a move: it is counted as staying where
            # it is, and is left out of the moves file and the per-rule table (2026-12-22: reading
            # "new HOT" from the plan before the holds overstated HOT by the 8 under-$100 rows).
            why = None
            if not (new_ds is None and old_ds is not None):
                why = held_reason(old_ds, new_ds, new_ver, today) or (NAME_ONLY_HOLD if id(li) in name_held else None)
                if not why and nt == "HOT" and ot != "HOT" and id(li) in hot_block:
                    why = HOT_HOLD + hot_block[id(li)]
            moves[(ot or "none", (ot if why else nt) or "none")] += 1
            same_score = core(new_ds) == core(old_ds)
            dated = isinstance(old_ds, dict) and bool(old_ds.get(SCORED_ON))
            old_sig = set((old_ds or {}).get("signals") or []) if isinstance(old_ds, dict) else set()
            new_sig = set((new_ds or {}).get("signals") or []) if isinstance(new_ds, dict) else set()
            held_now = (new_ds or {}).get("held_signals") or [] if isinstance(new_ds, dict) else []
            rules = []
            if (old_sig - new_sig) & {"tax_lien", "tax_sale", "tax_lien_chronic"} and any(h.startswith("tax:") for h in held_now):
                rules.append("tax: one completed late year")
            if "incarceration" in old_sig - new_sig and any(h.startswith("incarceration:") for h in held_now):
                rules.append("prison or jail: " + next(h for h in held_now if h.startswith("incarceration:")).split(": ", 1)[1])
            if "divorce" in old_sig - new_sig:
                rules.append("divorce: " + next((h.split(": ", 1)[1] for h in held_now if h.startswith("divorce:")),
                                                 "outside the 5-year window, or not the owner's own case"))
            if why:
                rules = []
            for r_ in rules:
                rule_moves[(r_, ot or "none", nt or "none")] += 1
            if moves_fh and not why and (rules or nt == "HOT" or ot == "HOT" or (ot and nt and ot != nt)):
                moves_fh.write(json.dumps({
                    "id": lid, "key": key_of[lid], "source": li.source, "state": li.state, "county": li.county,
                    "parcel": li.parcel_id, "type": getattr(li.listing_type, "value", li.listing_type),
                    "from": ot, "to": nt, "rules": rules, "held": held_now,
                    "old": {k: (old_ds or {}).get(k) for k in ("score", "stack", "signals", "categories")},
                    "new": {k: (new_ds or {}).get(k) for k in ("score", "stack", "signals", "categories", "tier_reason")},
                    "verdicts": [(r.get("signal"), r.get("verdict")) for r in (new_ver or []) if isinstance(r, dict)]},
                    default=str) + "\n")
            tax_upd, tax_old = tax_changes.get(id(li), ({}, {}))
            if li.raw.get("board_category") != cat_before[id(li)]:   # the scorer's category label
                c["rows given a board category"] += 1
                tax_upd = {**tax_upd, "board_category": li.raw.get("board_category")}
                tax_old = {**tax_old, "board_category": cat_before[id(li)]}
            if tax_upd:
                c["rows whose tax fields changed from the county check"] += 1
            if id(li) in equity_changes:      # a data fix: written even where the score is held
                eq_upd, eq_old = equity_changes[id(li)]
                c["rows whose equity block changed"] += 1
                tax_upd, tax_old = {**tax_upd, **eq_upd}, {**tax_old, **eq_old}
            if new_ds is None and old_ds is not None:
                if tax_upd:
                    by_key[key_of[lid]].append((tax_upd, tax_old, lid))
                c["left alone: every row on the parcel is sold (the scorer removes the stack)"] += 1
                continue
            if why:
                c["held, stored score kept: " + why] += 1
                if held_fh:
                    held_fh.write(json.dumps({"id": lid, "key": key_of[lid], "ledger_key": (row_keys(li) or [None])[0],
                                              "source": li.source, "reason": why, "stored_tier": ot, "would_be": nt}) + "\n")
                if tax_upd:      # the score is held, the county's figures are not in doubt
                    by_key[key_of[lid]].append((tax_upd, tax_old, lid))
                continue
            if same_score and new_ver == old_ver and not tax_upd and (dated or new_ds is None):
                c["unchanged"] += 1
                continue
            if isinstance(new_ds, dict):
                # additive: when this score was computed. Nothing reads it but staleness checks.
                new_ds = dict(new_ds)
                new_ds[SCORED_ON] = today.isoformat()
            if same_score and new_ver == old_ver:
                c["score confirmed: only the scored-on date added"] += 1
            else:
                c["changed"] += 1
                c["changed: the stack"] += not same_score
                c["changed: the verdict list"] += new_ver != old_ver
            upd = {"distress_stack": new_ds, **tax_upd}
            if new_ver != old_ver:
                upd["verification"] = new_ver
            by_key[key_of[lid]].append((upd, {"distress_stack": old_ds, "verification": old_ver, **tax_old}, lid))
        in_batch = Counter(key_of[before[id(li)][0]] for li in lis)
        patches, id_patches, undo = route_writes(by_key, per_key, in_batch, c, by_id=args.by_id)
        c["rows to patch"] += sum(per_key[k] for k in patches) + len(id_patches)
        if args.by_id and not args.apply and id_patches:
            # the checks patch_rows_by_id makes before it writes, with nothing written
            for what, n in check_ids(id_patches).items():
                c[f"by row id, checked without writing: {what}"] += n
        if args.apply and (patches or id_patches):
            t2 = time.time()
            UNDO_DIR.mkdir(parents=True, exist_ok=True)
            with open(undo_path, "a") as fh:
                for u in undo:
                    fh.write(json.dumps(u, default=str) + "\n")
            try:
                with board_lock(docs.parent, owner="score_board_streaming", wait=1800, poll=10):
                    res = patch_existing_rows(patches, {"score_board_streaming": f"{len(patches)} keys"},
                                              docs_dir=docs) if patches else {}
                    # a weak key the patch path refused: the same rows, by id
                    for key in res.get("unsafe_identity_skipped") or []:
                        for u, _old, lid_ in by_key.get(key, []):
                            id_patches[lid_] = {"_expect_key": key, "raw": u}
                    if id_patches:
                        rid = patch_rows_by_id(id_patches, {"score_board_streaming": f"{len(id_patches)} ids"},
                                               docs_dir=docs)
                        c["rows written by row id"] += int(rid.get("applied") or 0)
                        c["by row id: stale or missing id, not written"] += int(rid.get("stale") or 0) + int(rid.get("not_found") or 0)
            except BoardLockBusy as exc:
                print(f"{exc}: stopped, nothing more written.")
                return 1
            c["rows written"] += int(res.get("applied") or 0)
            c["weak key refused by the patch path, written by row id instead"] += len(res.get("unsafe_identity_skipped") or [])
            t_write += time.time() - t2
    if moves_fh:
        moves_fh.close()
    if held_fh:
        held_fh.close()
    n = c["rows read"]
    print(f"as of {today}. {'APPLIED' if args.apply else 'DRY RUN: nothing written'}.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print("tier, stored -> scored now:")
    for (a, b), m in sorted(moves.items(), key=lambda x: -x[1]):
        print(f"  {a} -> {b}: {m:,}")
    if rule_moves:
        print("rows an owner rule of 2026-12-22 took a signal from (rule: stored tier -> tier now):")
        for (r_, a, b), m in sorted(rule_moves.items(), key=lambda x: (x[0][0], -x[1])):
            print(f"  {r_}: {a} -> {b}: {m:,}")
    rate = n / max(t_score, 1e-9) * 60
    print(f"timing: plan {t_plan:.0f}s; read+verdicts+score {t_score:.0f}s for {n:,} rows ({rate:,.0f} rows/min)"
          + (f"; write {t_write:.0f}s ({c['rows written'] / max(t_write, 1e-9) * 60:,.0f} rows/min)" if args.apply else "")
          + f"; peak memory {rss_mb():,.0f} MB")
    if total_rows and n:
        print(f"whole board at this rate: {total_rows:,} rows, about {t_plan / 60 + total_rows / rate:,.0f} min to score"
              + (f" and {total_rows * (c['rows to patch'] / n) / max(c['rows written'] / max(t_write, 1e-9) * 60, 1e-9):,.0f} min to write"
                 if args.apply and c["rows written"] else ""))
    if args.apply and c["rows written"]:
        print(f"undo file: {undo_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
