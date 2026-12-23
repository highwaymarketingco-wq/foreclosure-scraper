#!/usr/bin/env python3
"""Resumable Wake NC Register of Deeds backfill (raw['rod']) over the checkHuman HTTP path.

Proven path (docs/reports/2026-12-21_wake_rod_recaptcha_http.md): GET /web/user/disclaimer,
2Captcha reCAPTCHA v2, POST /web/checkHuman, POST /web/user/disclaimer, then rod/nc_tyler.py's
Self-Service flow (searchPost / searchResults / parse_selfservice) unchanged.

Stages (state lives in docs/handoff/wake_rod_backfill/):
  select   stream the board READ-ONLY (no lock), write targets.jsonl: every NC/Wake row with an
           owner and no raw['rod'], minus rows already applied and rows whose dedupe_key is shared
           (patch_existing_rows would refuse them, so they would be re-selected forever).
  lookup   one 2Captcha session, one search per DISTINCT owner name, append to results.jsonl.
           A failed / unreadable / session-lost / rate-limited lookup, or a truncated one with no
           matching party, is status "not_searched" and is NEVER written to the board.
  apply    patch finished lookups onto the board in batches; each batch takes its own
           board_lock() (one patch_existing_rows pass; no with_board_lock.sh wrapper), never one lock for the run.
  status   counts from the state files.

  --dry-run on select/lookup/apply does everything except write the board / state.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
os.environ.setdefault("BOARD_PATCH_ALLOW_LARGE", "1")

STATE_DIR = REPO / "docs" / "handoff" / "wake_rod_backfill"
ROOT = "https://rodrecords.wake.gov/web"
SITEKEY = "6LemVGAUAAAAAB_iW1wbaE4_s0Z5SoSakm6GI8St"
SEARCH_ID = "DOCSEARCH341S2"
XHR = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}
MAX_ATTEMPTS = 3            # a name that stays not_searched after this many runs is parked
SPEND_CAP_USD = 3.0

_BUSINESS_WORDS = {
    "APARTMENT", "APARTMENTS", "GARDENS", "GARDEN", "FLATS", "VILLAGE", "VILLAGES", "PROPERTIES",
    "PROPERTY", "HOMES", "HOME", "PARK", "PLACE", "RESIDENCES", "CROSSING", "COMMONS", "TOWNHOMES",
    "CONDOMINIUMS", "HOLDINGS", "INVESTMENTS", "REALTY", "TRUST", "CHURCH", "ASSOCIATION", "ESTATES",
    "DEVELOPMENT", "PARTNERS", "VENTURES", "GROUP", "BANK", "CAPITAL", "ENTERPRISES", "MANAGEMENT",
}


# --------------------------------------------------------------------------------------------
# pure helpers (tested)
# --------------------------------------------------------------------------------------------

def is_wake_nc(rec: dict) -> bool:
    if (rec.get("state") or "").upper() != "NC":
        return False
    county = (rec.get("county") or "").strip().upper().replace(" COUNTY", "")
    return county == "WAKE"


def needs_rod(rec: dict) -> bool:
    """A Wake NC row with an owner and no raw['rod'] at all (an existing rod, even a clean
    negative, means it was already checked)."""
    if not is_wake_nc(rec) or not (rec.get("owner_name") or "").strip():
        return False
    raw = rec.get("raw")
    return not (isinstance(raw, dict) and "rod" in raw)


def query_owner(name: str):
    """OwnerName to search. parse_owner() mangles business names it does not recognise as entities
    ('FLATS AT 540' -> 'AT, FLATS'); those are searched as the full cleaned name, as an entity."""
    from foreclosure_scraper.rod.nc_chain import OwnerName, parse_owner
    who = parse_owner(name)
    if who is None:
        return None
    if who.entity:
        return who
    toks = re.sub(r"[^A-Za-z0-9 ]", " ", name or "").upper().split()
    if (any(re.search(r"\d", t) for t in toks) or any(t in _BUSINESS_WORDS for t in toks)
            or " AT " in f" {' '.join(toks)} " or " OF " in f" {' '.join(toks)} "):
        full = " ".join(toks)
        return OwnerName(raw=name, last=full, entity=True) if full else None
    return who


def match_records(who, records: list) -> list:
    """Index records with at least one party that names this owner (same_party)."""
    from foreclosure_scraper.rod.nc_chain import same_party
    out = []
    for r in records:
        if any(same_party(who, p) for p in list(r.grantors) + list(r.grantees)):
            out.append(r)
    return out


def build_rod(who, records: list, truncated: bool, now: datetime) -> Optional[dict]:
    """raw['rod'] for one finished lookup, or None when it must stay unrecorded (not searched).

    zero parties matching + truncated listing  -> None (we saw only part of a long list)
    zero parties matching, complete listing     -> clean negative (screened_none_found)
    some matching                               -> classify_rod_docs summary (+ truncated flag)
    """
    from foreclosure_scraper.enrichment_generic_rod import _EMPTY
    from foreclosure_scraper.rod.classify import classify_rod_docs
    from foreclosure_scraper.rod.nc_chain import to_rod_doc
    mine = match_records(who, records)
    if not mine:
        if truncated:
            return None
        summ = dict(_EMPTY)
        summ.update({"fetched_at": now.isoformat(), "screened_none_found": True,
                     "platform": "wake_rod_http"})
        return summ
    docs = [to_rod_doc(r, "NC", "Wake", "tyler_recorder") for r in mine]
    summ = classify_rod_docs(docs, "generic_rod")
    summ["fetched_at"] = now.isoformat()
    summ["platform"] = "wake_rod_http"
    if truncated:
        summ["truncated"] = True
    return summ


def select_targets(rows: Iterable[dict], applied: set, key_fn) -> tuple[list[dict], Counter]:
    """(targets, stats). A target is {key, name}. Excludes rows already having raw['rod'], rows
    already applied (by key), and rows sharing a dedupe_key with another pending row."""
    stats: Counter = Counter()
    pending: list[tuple[str, str]] = []
    for rec in rows:
        if not is_wake_nc(rec):
            continue
        stats["wake_rows"] += 1
        if not (rec.get("owner_name") or "").strip():
            stats["no_owner"] += 1
            continue
        if not needs_rod(rec):
            stats["has_rod"] += 1
            continue
        key = key_fn(rec)
        if key is None:
            stats["unkeyable"] += 1
            continue
        if key in applied:
            stats["applied_not_yet_visible"] += 1
            continue
        pending.append((key, rec["owner_name"].strip()))
    counts = Counter(k for k, _ in pending)
    out = []
    for k, n in pending:
        if counts[k] > 1:
            stats["shared_key_skipped"] += 1
            continue
        out.append({"key": k, "name": n})
    stats["selected"] = len(out)
    return out, stats


def lookup_state(results: list[dict]) -> dict[str, dict]:
    """Latest line per name wins; attempts are summed."""
    cur: dict[str, dict] = {}
    for r in results:
        prev = cur.get(r["name"])
        att = (prev or {}).get("attempts", 0) + 1
        cur[r["name"]] = {**r, "attempts": att}
    return cur


def names_to_lookup(targets: list[dict], state: dict[str, dict], limit: Optional[int] = None) -> list[str]:
    """Distinct names not finished (ok) and not parked, never-tried first."""
    seen, fresh, retry = set(), [], []
    rows_per_name = Counter(t["name"] for t in targets)     # biggest owners first: most rows per lookup
    for t in sorted(targets, key=lambda t: -rows_per_name[t["name"]]):
        n = t["name"]
        if n in seen:
            continue
        seen.add(n)
        s = state.get(n)
        if s is None:
            fresh.append(n)
        elif s["status"] != "ok" and s["attempts"] < MAX_ATTEMPTS:
            retry.append(n)
    out = fresh + retry
    return out[:limit] if limit else out


def make_patches(targets: list[dict], state: dict[str, dict], applied: set) -> dict[str, dict]:
    patches = {}
    for t in targets:
        s = state.get(t["name"])
        if s and s["status"] == "ok" and s.get("rod") and t["key"] not in applied:
            patches[t["key"]] = {"raw": {"rod": s["rod"]}}
    return patches


# --------------------------------------------------------------------------------------------
# state files
# --------------------------------------------------------------------------------------------

def _read_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    with open(p) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass       # a torn last line from a killed run
    return out


def _append_jsonl(p: Path, rows: Iterable[dict]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
        f.flush()
        os.fsync(f.fileno())


def applied_keys() -> set:
    return {r["key"] for r in _read_jsonl(STATE_DIR / "applied.jsonl")}


# --------------------------------------------------------------------------------------------
# select
# --------------------------------------------------------------------------------------------

def _key_fn():
    from foreclosure_scraper.models import Listing

    def fn(rec):
        try:
            return Listing.model_validate(rec).dedupe_key()
        except Exception:  # noqa: BLE001
            return None
    return fn


def cmd_select(args) -> int:
    from foreclosure_scraper.board_stream import iter_board_rows
    t0 = time.time()
    rows = (r for r in iter_board_rows(REPO / "docs" / "listings.json.gz") if is_wake_nc(r))
    targets, stats = select_targets(rows, applied_keys(), _key_fn())
    names = {t["name"] for t in targets}
    print(f"select: {dict(stats)} distinct_names={len(names):,} ({time.time()-t0:.0f}s)")
    if args.dry_run:
        print("DRY RUN: targets.jsonl not written")
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / "targets.jsonl.tmp"
    tmp.write_text("".join(json.dumps(t) + "\n" for t in targets))
    tmp.replace(STATE_DIR / "targets.jsonl")
    (STATE_DIR / "select_stats.json").write_text(json.dumps(
        {"stats": dict(stats), "distinct_names": len(names), "at": datetime.now(timezone.utc).isoformat()}))
    return 0


# --------------------------------------------------------------------------------------------
# lookup
# --------------------------------------------------------------------------------------------

class RateLimited(Exception):
    pass


class SessionLost(Exception):
    pass


class WakeSession:
    def __init__(self, gap_s: float):
        from curl_cffi import requests as cr
        self.s = cr.Session(impersonate="chrome")
        self.gap = gap_s
        self._last = 0.0
        self.solves = 0

    def _pace(self):
        wait = self.gap - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def _get(self, url, **kw):
        self._pace()
        r = self.s.get(url, timeout=60, **kw)
        self._check(r)
        return r

    def _post(self, url, **kw):
        self._pace()
        r = self.s.post(url, timeout=60, **kw)
        self._check(r)
        return r

    @staticmethod
    def _check(r):
        if r.status_code in (429, 503) or r.status_code == 403:
            raise RateLimited(f"HTTP {r.status_code}")

    async def open(self):
        from foreclosure_scraper.enrichment_2captcha import solve_recaptcha_v2
        self.s.cookies.clear()
        self._get(ROOT + "/user/disclaimer")
        tok = await solve_recaptcha_v2(SITEKEY, ROOT + "/user/disclaimer")
        self.solves += 1
        if not tok:
            raise RuntimeError("2Captcha returned no token")
        ref = {"Referer": ROOT + "/user/disclaimer"}
        ch = self._post(ROOT + "/checkHuman", data={"g-recaptcha-response": tok}, headers={**XHR, **ref})
        if ch.text.strip().lower() != "true":
            raise RuntimeError(f"checkHuman answered {ch.text[:60]!r}")
        ac = self._post(ROOT + "/user/disclaimer", data={}, headers={**XHR, **ref})
        if ac.text.strip().lower() != "true":
            raise RuntimeError(f"disclaimer accept answered {ac.text[:60]!r}")

    def search(self, who):
        """(records, truncated). Raises SessionLost / RateLimited / RuntimeError for anything not a
        clean, fully read answer, so the caller records 'not searched'."""
        from foreclosure_scraper.rod.nc_tyler import (PAGE_CAP, no_results, parse_search_post,
                                                      parse_selfservice, selfservice_fields)
        url = f"{ROOT}/search/{SEARCH_ID}"
        form = self._get(url)
        if "/user/disclaimer" in str(form.url):
            raise SessionLost()
        post = self._post(f"{ROOT}/searchPost/{SEARCH_ID}",
                          data=selfservice_fields(who, "both", date.today().isoformat()),
                          headers={**XHR, "Referer": url})
        pages, problems = parse_search_post(post.text)
        if pages is None:
            if "/user/disclaimer" in str(post.url) or "disclaimer" in post.text[:2000].lower():
                raise SessionLost()
            raise RuntimeError("searchPost reply was not the expected JSON")
        if problems:
            raise RuntimeError(f"register refused the search: {str(problems)[:100]}")
        rows = []
        for k in range(1, min(pages, PAGE_CAP) + 1):
            pg = self._get(f"{ROOT}/searchResults/{SEARCH_ID}?page={k}", headers={"Referer": url})
            got = parse_selfservice(pg.text)
            if not got and "ss-search-row" not in pg.text and not (k == 1 and no_results(pg.text)):
                if "/user/disclaimer" in str(pg.url):
                    raise SessionLost()
                raise RuntimeError(f"results page {k} could not be read")
            rows += got
        return rows, pages > PAGE_CAP


async def _balance() -> Optional[float]:
    from foreclosure_scraper.enrichment_2captcha import get_account_balance
    try:
        return await get_account_balance()
    except Exception:  # noqa: BLE001
        return None


async def run_lookup(names: list[str], args) -> dict:
    stats: Counter = Counter()
    bal0 = await _balance()
    print(f"2captcha balance at start: {bal0}")
    sess = WakeSession(args.gap)
    results_path = STATE_DIR / "results.jsonl"
    backoff = 30.0
    consecutive_bad = 0
    opened = False
    started = time.time()
    for i, name in enumerate(names):
        if args.max_minutes and (time.time() - started) > args.max_minutes * 60:
            print("time budget reached")
            break
        if sess.solves and bal0 is not None and i % 25 == 0:
            b = await _balance()
            if b is not None and bal0 - b > args.spend_cap:
                print(f"STOP: spend {bal0 - b:.4f} passed cap {args.spend_cap}")
                break
        who = query_owner(name)
        rec = {"name": name, "at": datetime.now(timezone.utc).isoformat()}
        if who is None:
            rec.update(status="not_searched", reason="unparseable name")
        else:
            rec["query"] = who.label if hasattr(who, "label") else who.last
            for attempt in range(3):
                try:
                    if not opened:
                        await sess.open()
                        opened = True
                    records, trunc = sess.search(who)
                    rod = build_rod(who, records, trunc, datetime.now(timezone.utc))
                    if rod is None:
                        rec.update(status="not_searched", reason="truncated listing, no party matched",
                                   instruments_seen=len(records))
                    else:
                        rec.update(status="ok", rod=rod, instruments_seen=len(records), truncated=trunc)
                    consecutive_bad = 0
                    backoff = 30.0
                    break
                except SessionLost:
                    opened = False
                    stats["session_lost"] += 1
                    rec.update(status="not_searched", reason="session lost")
                except RateLimited as e:
                    stats["rate_limited"] += 1
                    rec.update(status="not_searched", reason=f"rate limited: {e}")
                    print(f"rate limited ({e}); sleeping {backoff:.0f}s")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 900)
                    opened = False
                except Exception as e:  # noqa: BLE001
                    stats["error"] += 1
                    rec.update(status="not_searched", reason=f"{type(e).__name__}: {str(e)[:120]}")
                    opened = False
                    await asyncio.sleep(5)
                if rec.get("status") == "ok":
                    break
            if rec.get("status") != "ok":
                consecutive_bad += 1
        stats[rec["status"]] += 1
        if not args.dry_run:
            _append_jsonl(results_path, [rec])
        if (i + 1) % 25 == 0:
            print(f"  {i+1}/{len(names)} {dict(stats)}", flush=True)
        if consecutive_bad >= 8:
            print("STOP: 8 consecutive not-searched lookups; the site is refusing or the path changed")
            break
    bal1 = await _balance()
    stats["solves"] = sess.solves
    stats["balance_start"] = bal0
    stats["balance_end"] = bal1
    if bal0 is not None and bal1 is not None:
        stats["spend_usd"] = round(bal0 - bal1, 5)
    return dict(stats)


def cmd_lookup(args) -> int:
    targets = _read_jsonl(STATE_DIR / "targets.jsonl")
    if not targets:
        print("no targets.jsonl; run select first")
        return 1
    state = lookup_state(_read_jsonl(STATE_DIR / "results.jsonl"))
    names = names_to_lookup(targets, state)
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        names = [nm for k, nm in enumerate(names) if k % n == i]
    names = names[:args.max_names]
    print(f"distinct names pending: {len(names_to_lookup(targets, state)):,}; this run: {len(names):,}")
    if not names:
        return 0
    stats = asyncio.run(run_lookup(names, args))
    print("lookup stats:", stats)
    if not args.dry_run:
        _append_jsonl(STATE_DIR / "runs.jsonl", [{"at": datetime.now(timezone.utc).isoformat(), **stats}])
    return 0


# --------------------------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------------------------

def cmd_apply_batch(args) -> int:
    """One patch_existing_rows pass for the patches in a file, under its own ordinary
    board_lock() (shared on a routed board). Taken here only, never across lookups."""
    from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows
    patches = json.loads(Path(args.batch_file).read_text())
    with board_lock(REPO, owner="wake_rod_backfill", wait=getattr(args, "lock_wait", 1800)):
        res = patch_existing_rows(patches, {"notes": "Wake NC ROD lien-existence by owner name (checkHuman HTTP path)"},
                                  docs_dir=REPO / "docs")
    print("PATCH_RESULT " + json.dumps(res, default=str))
    return 0


def cmd_apply(args) -> int:
    targets = _read_jsonl(STATE_DIR / "targets.jsonl")
    state = lookup_state(_read_jsonl(STATE_DIR / "results.jsonl"))
    applied = applied_keys()
    patches = make_patches(targets, state, applied)
    print(f"finished lookups ready to apply: {len(patches):,} rows")
    if args.dry_run or not patches:
        print("DRY RUN: board untouched" if args.dry_run else "nothing to apply")
        return 0
    keys = list(patches)
    for b in range(0, len(keys), args.batch):
        if args.max_batches is not None and b // args.batch >= args.max_batches:
            break
        chunk = {k: patches[k] for k in keys[b:b + args.batch]}
        bf = STATE_DIR / "batch_current.json"
        bf.write_text(json.dumps(chunk))
        t0 = time.time()
        p = subprocess.run(
            [str(REPO / ".venv/bin/python"), "scripts/backfill_wake_rod.py", "apply-batch",
             "--batch-file", str(bf), "--lock-wait", str(args.lock_wait)],
            cwd=REPO, capture_output=True, text=True)
        out = p.stdout + p.stderr
        m = re.search(r"PATCH_RESULT (\{.*\})", out)
        if p.returncode != 0 or not m:
            print(f"batch {b // args.batch} FAILED rc={p.returncode}: {out[-600:]}")
            return 1
        res = json.loads(m.group(1))
        print(f"batch {b // args.batch}: {len(chunk)} rows, {time.time()-t0:.0f}s -> {res}")
        if not res.get("written"):
            print("not written; stopping")
            return 1
        _append_jsonl(STATE_DIR / "applied.jsonl", [{"key": k, "at": datetime.now(timezone.utc).isoformat()} for k in chunk])
    return 0


def cmd_status(args) -> int:
    targets = _read_jsonl(STATE_DIR / "targets.jsonl")
    state = lookup_state(_read_jsonl(STATE_DIR / "results.jsonl"))
    names = {t["name"] for t in targets}
    c = Counter()
    for n in names:
        s = state.get(n)
        c["never_tried" if s is None else s["status"] + ("_parked" if s["status"] != "ok" and s["attempts"] >= MAX_ATTEMPTS else "")] += 1
    ok_rows = sum(1 for t in targets if state.get(t["name"], {}).get("status") == "ok")
    print(json.dumps({"target_rows": len(targets), "distinct_names": len(names), "names": dict(c),
                      "rows_with_finished_lookup": ok_rows, "rows_applied": len(applied_keys())}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("select", "lookup", "apply", "status", "apply-batch"):
        sp = sub.add_parser(n)
        sp.add_argument("--dry-run", action="store_true")
        if n == "lookup":
            sp.add_argument("--max-names", type=int, default=100)
            sp.add_argument("--gap", type=float, default=1.0, help="seconds between requests")
            sp.add_argument("--max-minutes", type=float, default=0)
            sp.add_argument("--shard", default="", help="i/n: take every n-th pending name, offset i")
            sp.add_argument("--spend-cap", type=float, default=SPEND_CAP_USD)
        if n == "apply":
            sp.add_argument("--batch", type=int, default=1500)
            sp.add_argument("--max-batches", type=int, default=None)
            sp.add_argument("--lock-wait", type=int, default=1800, help="seconds to wait for the board lock, per batch")
        if n == "apply-batch":
            sp.add_argument("--batch-file", required=True)
            sp.add_argument("--lock-wait", type=int, default=1800)
    args = ap.parse_args(argv)
    return {"select": cmd_select, "lookup": cmd_lookup, "apply": cmd_apply, "status": cmd_status,
            "apply-batch": cmd_apply_batch}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
