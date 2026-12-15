#!/usr/bin/env python3
"""Sweep loss-class deeds into data/deed_index.db, then stamp repeat_tax_loss.

The feed behind Dirty Deeds Tier A #34 (docs/deed_index_scoping_2026-09-20.md):
trustee's, commissioner's and sheriff's deeds for the counties whose Register of
Deeds runs on the CCHS classic-ASP platform (Burke, Cleveland, Henderson,
Lincoln). The sweep fills a sidecar SQLite file; enrich_repeat_tax_loss reads it
and tags board owners who lost a parcel earlier and still hold another.

DRY RUN BY DEFAULT. With no flag this prints the plan and the current sidecar
coverage. It makes no request, opens no board file and writes nothing.

    python scripts/backfill_deed_index.py                    # dry run
    python scripts/backfill_deed_index.py --preview-board    # dry run + read-only board match count
    python scripts/backfill_deed_index.py --sweep-only       # fetch into the sidecar, board untouched
    python scripts/backfill_deed_index.py --apply            # sweep, then join to the board and write it

--preview-board streams the published board with board_stream (constant memory,
read-only). --apply does the same first and stops if no board owner can match, so
the expensive join only happens when it can change something; the join itself now
streams too (see join_board's docstring) rather than calling the 2.8GB load_board.
Run it as the only board process (8GB Mac), and pass --from-year 2026 on later
runs, since the sidecar is upserted and old years are already in it.

NOTE on --preview-board's gate: count_candidate_owners() only matches against the
SIDECAR's loser_names (deed_index_rows) -- it does not see losses that join_board's
own pass 1 finds from board rows' own deed_chain distress_transfers. A sidecar-only
"no candidates" reading can still skip a real board-internal match. Pre-existing
behavior, unchanged here (an OOM-safety rewrite is not the place to also change what
counts as "nothing to do") -- flagged for whoever next touches this gate.

POLITENESS. Requests go through the throttled shared client (about one a second
per host). One CCHS host is one wall: the first 403, Cloudflare challenge, CAPTCHA
or login page stops that host for the rest of the run, the other counties on it
are skipped, and the run exits 2. Nothing retries a wall or tries to get past it.
"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import deed_index  # noqa: E402
from foreclosure_scraper import enrichment_repeat_tax_loss as RTL  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_repeat_tax_loss import count_candidate_owners  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.rod import cchs  # noqa: E402
from foreclosure_scraper.rod.inst_class import LOSS_CLASSES, classify_instrument  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None

DEFAULT_COUNTIES = ("Burke", "Cleveland", "Henderson", "Lincoln")
DEFAULT_FROM_YEAR = 2010
AVG_SECONDS_PER_REQUEST = 1.15      # http_client: 0.8s floor plus up to 0.7s jitter, per host


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="sweep, then join to the board and write it (needs the board lock)")
    mode.add_argument("--sweep-only", action="store_true",
                      help="fetch into the sidecar; do not touch the board")
    ap.add_argument("--no-sweep", action="store_true",
                    help="with --apply: skip the fetch and join from the sidecar as it is")
    ap.add_argument("--preview-board", action="store_true",
                    help="read-only: count board owners that match an indexed loser (board_stream)")
    ap.add_argument("--counties", default=",".join(DEFAULT_COUNTIES),
                    help="comma-separated NC county names (CCHS classic-ASP counties only)")
    ap.add_argument("--from-year", type=int, default=DEFAULT_FROM_YEAR)
    ap.add_argument("--to-year", type=int, default=date.today().year)
    ap.add_argument("--db", default=None, help=f"sidecar path (default {deed_index.DB_PATH})")
    ap.add_argument("--docs", default=str(REPO / "docs"), help="board directory")
    return ap.parse_args(argv)


def build_plan(counties, from_year: int, to_year: int) -> list[dict]:
    years = max(0, to_year - from_year + 1)
    out = []
    for county in counties:
        cfg = cchs.CCHS_COUNTIES.get(("NC", county))
        out.append({
            "county": county,
            "host": cfg[0] if cfg else None,
            "years": years,
            # 3 bootstrap pages, then a search and a getall per year window. Windows
            # with no rows skip the getall and windows at the cap split, so this is
            # an estimate, not a bound.
            "est_requests": (3 + 2 * years) if cfg else 0,
        })
    return out


def print_plan(plan: list[dict], from_year: int, to_year: int) -> None:
    print(f"plan: {len(plan)} counties, {from_year}..{to_year}, one search window per year")
    for p in plan:
        if p["host"] is None:
            print(f"  {p['county']:<10} not a CCHS classic-ASP county, will be skipped")
            continue
        mins = p["est_requests"] * AVG_SECONDS_PER_REQUEST / 60
        print(f"  {p['county']:<10} host {p['host']}  ~{p['est_requests']} requests  ~{mins:.1f} min")
    hosts = sorted({p["host"] for p in plan if p["host"]})
    print(f"  hosts touched: {', '.join(hosts) or 'none'} (one wall stops a host and exits 2)")


def print_coverage(db_path) -> None:
    path = Path(db_path) if db_path else deed_index.DB_PATH
    if not path.exists():
        print(f"sidecar {path}: not built yet")
        return
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)     # a dry run must not write
    con.row_factory = sqlite3.Row
    try:
        rows = deed_index.coverage(con)
    finally:
        con.close()
    print(f"sidecar {path}: {sum(r['docs'] for r in rows)} instruments")
    for r in rows:
        print(f"  {r['county']:<10} {r['state']}  {r['docs']} docs, {r['loss_docs']} loss, "
              f"{r['with_losers']} name a loser, {r['min_date']}..{r['max_date']}")


async def sweep_counties(counties, from_year: int, to_year: int, con) -> dict:
    """Sweep each county in turn into the sidecar. A walled host is skipped from
    then on; the result says which counties fetched, which were skipped, and why."""
    start, end = date(from_year, 1, 1), min(date(to_year, 12, 31), date.today())
    summary = {"counties": {}, "walled": {}, "flagged": 0}
    for county in counties:
        cfg = cchs.CCHS_COUNTIES.get(("NC", county))
        if not cfg:
            summary["counties"][county] = {"skipped": "not a CCHS classic-ASP county"}
            continue
        host = cfg[0]
        if host in summary["walled"]:
            summary["counties"][county] = {"skipped": f"host {host} already walled"}
            continue
        res = await cchs.sweep_loss_instruments("NC", county, start, end)
        written = deed_index.upsert(con, res.instruments) if res.instruments else 0
        summary["counties"][county] = {
            "host": host, "requests": res.requests, "windows_with_rows": res.windows,
            "party_rows": res.rows, "instruments": written, "kinds": list(res.kinds),
            "kinds_source": res.kinds_source, "truncated": res.truncated,
            "problems": res.problems, "walled": res.walled,
        }
        if res.walled:
            summary["walled"][host] = res.walled
        if res.walled or res.problems or res.truncated:
            summary["flagged"] += 1
    return summary


def print_sweep(summary: dict) -> None:
    for county, s in summary["counties"].items():
        if "skipped" in s:
            print(f"  {county:<10} skipped: {s['skipped']}")
            continue
        print(f"  {county:<10} {s['instruments']} instruments from {s['party_rows']} party rows, "
              f"{s['requests']} requests, kinds {','.join(s['kinds'])} ({s['kinds_source']})")
        if s["walled"]:
            print(f"    WALL: {s['walled']}. Host stopped, not retried.")
        for w in s["truncated"]:
            print(f"    TRUNCATED window at the row cap: {w}")
        for pr in s["problems"]:
            print(f"    PROBLEM: {pr}")


def preview_board(docs_dir, loss_rows: list[dict]) -> dict:
    """Read-only. Streams the published board (no lazy-detail sidecar, no Listing
    objects) and counts owners that equal an indexed loser."""
    return count_candidate_owners(iter_board_rows(Path(docs_dir) / "listings.json.gz"), loss_rows)


def join_board(docs_dir, loss_rows: list[dict]) -> dict:
    """REWRITTEN 2026-12-14: used to call load_board() (the whole board) unconditionally --
    the same OOM risk fixed across the rest of this script family today.

    enrich_repeat_tax_loss()'s own two passes need a cross-row "losers" index built from
    EVERY row's own raw['deed_chain'] before pass 2 can tag anything -- not a cheaply
    filterable subset the way every other fix today was, since pass 1 can't know in advance
    which rows will turn out to matter. But the EXPENSIVE part of each pass (reading
    raw['deed_chain']) only has to happen for rows that already pass a cheap, narrow
    pre-filter evaluated straight off the streamed dict: pass 1's is "does this row have any
    deed_chain.summary.distress_transfers" (most rows: no); pass 2's is "does this row's
    owner_name+county+state match a key pass 1 built" (most rows: no, once pass 1 has run).
    So two streamed passes over the board, each discarding a non-matching row immediately,
    replace one load_board() that would hold all ~913K rows' full raw payloads at once.

    enrich_repeat_tax_loss() itself is left unchanged, not folded into this streaming shape:
    main.py's own pipeline calls it directly on an already-small `enriched` batch (a real,
    live caller, not a dead path), and its Iterable[Listing] signature plus materializing
    `list(listings)` can't be made streaming-safe without a load-bearing signature change
    there too -- out of scope for an OOM fix to one script. Instead this reuses RTL's own
    private pure functions (_name_key, _property_key, _county_key, _pid_norm, _loss_identity,
    _same_property, _listing_book_pages) so the matching logic is identical to
    enrich_repeat_tax_loss()'s -- only the orchestration (one materialized list vs. two
    streamed passes) differs.
    """
    path = Path(docs_dir) / "listings.json.gz"
    losers: dict[tuple, list] = {}
    seen: set = set()
    stats = {"losses_indexed": 0, "index_rows": len(loss_rows)}

    def add(name, county, state, loss) -> None:
        key = RTL._name_key(name)
        if key is None:
            return
        ident = (key, county, state, RTL._loss_identity(loss))
        if ident in seen:                  # the same deed reached us by two routes
            return
        seen.add(ident)
        losers.setdefault((key[0], key[1], county, state), []).append(loss)
        stats["losses_indexed"] += 1

    # Pass 1: index loser names from every row's own deed_chain, same as RTL's pass 1(a).
    scanned = tagged_before = 0
    for rec in iter_board_rows(path):
        scanned += 1
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if raw.get("repeat_tax_loss"):
            tagged_before += 1
        dc = raw.get("deed_chain")
        if not isinstance(dc, dict):
            continue
        transfers = (dc.get("summary") or {}).get("distress_transfers") or []
        if not transfers or not rec.get("county") or not rec.get("state"):
            continue
        county = RTL._county_key(rec["county"])
        state = rec["state"].upper()
        li = Listing.model_construct(parcel_id=rec.get("parcel_id"),
                                      street_address=rec.get("street_address"),
                                      source_url=rec.get("source_url"))
        lost_property_key = RTL._property_key(li)
        lost_pid_norm = RTL._pid_norm(rec.get("parcel_id"))
        for t in transfers:
            if not isinstance(t, dict):
                continue
            inst_class = t.get("inst_class") or classify_instrument(t.get("doc_type"))
            if inst_class not in LOSS_CLASSES:
                continue
            grantors = t.get("grantors") or ([t["grantor"]] if t.get("grantor") else [])
            _kind, names = deed_index.derive_loss(
                inst_class, [deed_index.Party(str(g)) for g in grantors],
                str(t.get("description") or ""))
            for name in names:
                add(name, county, state, {
                    "date": t.get("date"), "doc_type": t.get("doc_type"), "inst_class": inst_class,
                    "book": t.get("book"), "page": t.get("page"),
                    "lost_property_key": lost_property_key, "lost_pid_norm": lost_pid_norm,
                    "lost_parcel_id": rec.get("parcel_id"), "lost_source": rec.get("source"),
                })

    # Pass 1(b): the sidecar. Tiny, independent of board size -- unchanged shape.
    for row in loss_rows:
        if not row.get("county") or not row.get("state"):
            continue
        county = RTL._county_key(row["county"])
        state = row["state"].upper()
        pid = RTL._pid_norm(row.get("parcel_id"))
        for name in row.get("loser_names") or []:
            add(name, county, state, {
                "date": row.get("recorded_date"), "doc_type": row.get("inst_code") or row.get("inst_class"),
                "inst_class": row.get("inst_class"), "book": row.get("book"), "page": row.get("page"),
                "lost_property_key": f"pid:{pid}" if pid else f"doc:{row.get('doc_key')}",
                "lost_pid_norm": pid, "lost_parcel_id": row.get("parcel_id"), "lost_source": "deed_index",
            })

    stats.update(board_rows=scanned, tagged_before=tagged_before)
    if not losers:
        stats.update(tagged_rows=0, tagged_after=tagged_before, written=False)
        return stats

    # Pass 2: every row's owner_name against the index pass 1 built. Candidates (rows whose
    # owner matches SOME indexed loser) are the only ones that need raw['deed_chain']['transfers']
    # read (for the self-match exclusion) or a dedupe_key computed.
    targets: list = []
    keys: list = []
    new_raws: list = []
    for rec in iter_board_rows(path):
        owner_name, county_raw, state_raw = rec.get("owner_name"), rec.get("county"), rec.get("state")
        if not owner_name or not county_raw or not state_raw:
            continue
        key = RTL._name_key(owner_name)
        if key is None:
            continue
        county = RTL._county_key(county_raw)
        state = state_raw.upper()
        candidates = losers.get((key[0], key[1], county, state))
        if not candidates:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        li = Listing.model_construct(
            **{k: rec.get(k) for k in _IDENTITY_FIELDS}, source=rec.get("source"),
            owner_name=owner_name, raw=raw)
        this_property = RTL._property_key(li)
        this_pid = RTL._pid_norm(rec.get("parcel_id"))
        book_pages = RTL._listing_book_pages(li)
        other_losses = [c for c in candidates
                        if not RTL._same_property(this_property, this_pid, book_pages, c)]
        if not other_losses:
            continue
        other_losses.sort(key=lambda c: c.get("date") or "", reverse=True)
        new_raw = {
            "repeat_tax_loss": {
                "prior_losses": len(other_losses),
                "most_recent_loss_date": other_losses[0]["date"],
                "most_recent_loss_doc_type": other_losses[0]["doc_type"],
                "most_recent_loss_class": other_losses[0].get("inst_class"),
                "county": county, "state": state,
            },
            "deed_index": [
                {"inst_class": c.get("inst_class"), "date": c.get("date"), "book": c.get("book"),
                 "page": c.get("page"), "role": "grantor", "county": county}
                for c in other_losses[:RTL._EVIDENCE_MAX]
            ],
        }
        targets.append(li)
        keys.append(_dedupe_key(li))
        new_raws.append((new_raw, bool(raw.get("repeat_tax_loss"))))

    key_counts: dict = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1
    patches: dict = {}
    newly_tagged = 0
    for key, (new_raw, was_tagged) in zip(keys, new_raws):
        if key is None or key_counts.get(key, 0) > 1:
            continue
        patches[key] = {"raw": new_raw}
        if not was_tagged:
            newly_tagged += 1

    stats.update(tagged_rows=len(patches), tagged_after=tagged_before + newly_tagged)
    if not patches:
        stats["written"] = False           # nothing changed: do not republish the board
        return stats

    with board_lock(REPO, owner="backfill_deed_index", wait=3600, poll=10):
        result = patch_existing_rows(patches, {"backfill_deed_index": stats["tagged_rows"]}, docs_dir=docs_dir)
    stats["written"] = True
    stats["applied"] = result.get("applied", 0)
    return stats


def main(argv=None) -> int:
    args = parse_args(argv)
    counties = [c.strip() for c in args.counties.split(",") if c.strip()]
    plan = build_plan(counties, args.from_year, args.to_year)
    exit_code = 0

    if not (args.apply or args.sweep_only):
        print("DRY RUN: no request made, no board opened, nothing written.")
        print_plan(plan, args.from_year, args.to_year)
        print_coverage(args.db)
        if args.preview_board:
            rows = deed_index.load_loss_rows(args.db)
            print(f"board preview (read-only stream): {preview_board(args.docs, rows)}")
        print("Re-run with --sweep-only to fetch, or --apply to fetch and join to the board.")
        return 0

    if not args.no_sweep:
        print_plan(plan, args.from_year, args.to_year)
        con = deed_index.connect(args.db)
        try:
            summary = asyncio.run(sweep_counties(counties, args.from_year, args.to_year, con))
            print_sweep(summary)
            if summary["counties"]:
                stats = deed_index.refresh_losers(con)
                print(f"losers refreshed: {stats['rows']} loss rows, {stats['updated']} updated, "
                      f"standing officers dropped: {stats['officers'] or 'none'}")
        finally:
            con.close()
        if summary["flagged"]:
            exit_code = 2                       # a wall, a shape problem or a capped window

    if not args.apply:
        print("sweep only: board not touched.")
        return exit_code

    loss_rows = deed_index.load_loss_rows(args.db)
    print(f"sidecar loss rows naming a loser: {len(loss_rows)}")
    if not loss_rows:
        print("nothing to join: board not touched.")
        return exit_code or 2
    preview = preview_board(args.docs, loss_rows)
    print(f"board preview (read-only stream): {preview}")
    if not preview["candidate_rows"]:
        print("no board owner equals an indexed loser: board not loaded, nothing written.")
        return exit_code
    stats = join_board(args.docs, loss_rows)
    print(f"joined: {stats}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
