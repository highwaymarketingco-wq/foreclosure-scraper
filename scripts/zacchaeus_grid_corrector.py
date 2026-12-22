#!/usr/bin/env python3
"""One-off corrector for law_firms.zacchaeus (ZLS NC tax foreclosure) upset-bid rows
(DPA audit 2026-12-22).

WHY A ONE-OFF, NOT A SCRAPER RUN. Listing.merge()'s "prefer non-null" policy means a
re-scrape's genuinely different sale_date/bid/deadline never displaces an already-set
value (fix for the general case assigned elsewhere, commit 86b394637 — see that commit's
own message). Until every live source is re-ingested through that fix, specific known-stale
zacchaeus rows need a direct, routed patch. Sessions must never invoke zacchaeus.py's own
_fetch_rows() (a stealth browser) themselves — that lane is Hermes's alone. This script
therefore takes the grid's rows as a FILE (JSON, the same per-row shape zacchaeus.py's own
_GRID_JS produces: office, parcel, status, sale, upset, opening_bid, current_bid, addr,
maps_url, ...), produced by Hermes.

Reuses zacchaeus.py's own _row_to_listing() to parse a row into a fresh Listing (so this
script's output matches exactly what a normal scraper run would have produced), then:
  * matches a fresh Listing against existing board.db rows (same source, same county,
    same normalized parcel_id) and patches ONLY the volatile fields (sale_date,
    upset_bid_deadline, opening_bid, auction_status, raw.zls, raw.upset_bid) via
    board_db.patch_rows_by_id() -- the routed, identity-safe path;
  * when a fresh row matches NO existing board row, adds it via board_db.append_new_rows()
    -- the routed path for brand-new listings, same dedupe signature check a normal
    scraper run gets;
  * when a fresh row's parcel matches MORE than one existing board row (the Guilford
    92526 pattern: one row from a county tax office, one from a town/municipal one),
    reports the duplicate-identity group instead of silently picking one -- this script
    never merges or deletes a row; it only reports the group so a human/the peer session
    decides how to fold the two taxing units together.

Usage:
    python scripts/zacchaeus_grid_corrector.py --input <grid.json> --db <board.db path>
    python scripts/zacchaeus_grid_corrector.py --input <grid.json> --db <board.db path> \
        --apply --undo-file <undo.jsonl>
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.scrapers.law_firms.zacchaeus import _row_to_listing  # noqa: E402
from foreclosure_scraper.models import Listing, TERMINAL_AUCTION_STATUSES  # noqa: E402

SLUG = "law_firms.zacchaeus"

# Only these fields are ever patched on an existing row -- the volatile set this source's
# own live grid genuinely re-reports every run; never an identity field.
_PATCH_FIELDS = ("sale_date", "upset_bid_deadline", "opening_bid", "auction_status")

# A town's county is a fixed geographic fact, so a muni-office reading with no county-office
# sibling in a given fetch can still be resolved without guessing -- confirmed against every
# "Town of X" / "City of X" tax_office string in data/zacchaeus_grid_2026-12-22.json. Left out
# deliberately: Maxton, which lies mostly in Robeson County but partly in Scotland County --
# for a town that spans counties this map must never guess; leave it to fresh_listings()'s
# sibling-backfill (if a county-office row for the same parcel appears in the same fetch) or
# to `unresolved` otherwise.
_MUNICIPALITY_COUNTY = {
    "laurinburg": "Scotland",
    "lumberton": "Robeson",
    "columbia": "Tyrrell",
    "dobbins heights": "Richmond",
    "ellerbe": "Richmond",
    "roper": "Washington",
    "williamston": "Martin",
}


def _muni_county(office: str | None) -> str | None:
    """'City of Laurinburg' / 'Town of Williamston' -> its county, or None (not in the map,
    or deliberately excluded because the town spans more than one county)."""
    m = re.match(r"^\s*(?:city|town)\s+of\s+(.+?)\s*$", str(office or ""), re.I)
    if not m:
        return None
    return _MUNICIPALITY_COUNTY.get(m.group(1).strip().casefold())


def _normalize_parcel(p: str | None) -> str:
    return "".join(ch for ch in (p or "").lower() if ch.isalnum())


def load_grid_rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text())
    if isinstance(data, dict):
        data = data.get("rows", data.get("data", []))
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list of grid row dicts (or {{'rows': [...]}})")
    return data


# zacchaeus._row_to_listing() reads the short keys its own _GRID_JS produces live
# (office/addr/sale/upset/notice_url); Hermes's captured-file format instead uses the
# longer, more readable names below (confirmed against data/zacchaeus_grid_2026-12-22.json).
# Remapped here rather than asking Hermes to match the scraper's internal shorthand.
_HERMES_KEY_ALIASES = {
    "tax_office": "office", "address": "addr", "sale_date": "sale",
    "upset_deadline": "upset", "notice_link": "notice_url",
}


def _normalize_row(row: dict) -> dict:
    out = dict(row)
    for hermes_key, scraper_key in _HERMES_KEY_ALIASES.items():
        if hermes_key in out and scraper_key not in out:
            out[scraper_key] = out[hermes_key]
    return out


def fresh_listings(rows: list[dict]) -> tuple[list[Listing], list[dict]]:
    """Returns (listings, tax_office_pairs). A parcel can appear twice in the SAME grid fetch --
    once under the county tax office, once under a town/city office (the Guilford-92526 pattern,
    confirmed live in data/zacchaeus_grid_2026-12-22.json: "Scotland County Tax Office" and "City
    of Laurinburg" sharing parcel 010013 29007, same sale, same amounts). zacchaeus._clean_county()
    resolves "<County> County" office strings but returns None for a city/town name, so the
    muni-side Listing would otherwise get county=None and plan_corrections() would misread it as a
    brand-new, county-less row instead of the SAME live update already captured from the county
    side. Backfilled here from a sibling fresh row sharing the same normalized parcel, and the pair
    is reported (never silently dropped) so the duplicate-identity pattern stays visible."""
    parsed: list[tuple[Listing, dict]] = []
    for row in rows:
        li = _row_to_listing(_normalize_row(row), SLUG)
        if li is not None:
            parsed.append((li, row))

    county_by_parcel: dict[str, str] = {}
    for li, _row in parsed:
        if li.county:
            county_by_parcel.setdefault(_normalize_parcel(li.parcel_id), li.county)

    pairs: list[dict] = []
    seen_parcels: dict[str, str] = {}
    out: list[Listing] = []
    for li, row in parsed:
        key = _normalize_parcel(li.parcel_id)
        office = row.get("tax_office") or row.get("office")
        if not li.county:
            backfilled = county_by_parcel.get(key)
            if backfilled:
                county_office = seen_parcels.get(key)
                pairs.append({"parcel_id": li.parcel_id, "resolved_county": backfilled,
                             "county_office": county_office, "muni_office": office})
                li.county = backfilled
            else:
                # no sibling in THIS fetch -- a town's county is still a fixed geographic
                # fact for every town this firm lists except one that spans counties
                # (_MUNICIPALITY_COUNTY's own docstring), so try the static map before
                # giving up and reporting it unresolved.
                by_map = _muni_county(office)
                if by_map:
                    pairs.append({"parcel_id": li.parcel_id, "resolved_county": by_map,
                                 "county_office": None, "muni_office": office})
                    li.county = by_map
        else:
            seen_parcels[key] = office
        out.append(li)
    return out, pairs


def _iso(v) -> str | None:
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def plan_corrections(fresh: list[Listing], conn: sqlite3.Connection) -> dict:
    """Read-only: returns {updates: [...], new_rows: [...], duplicate_groups: [...],
    unresolved: [...]}. unresolved holds a fresh row whose county is still None after
    fresh_listings()'s pair-backfill (its muni-office sibling wasn't in THIS fetch either) and
    that cannot be safely matched or added -- never appended as a county-less board row, and
    never guessed onto a county it did not itself name."""
    updates = []
    new_rows = []
    new_rows_by_key: dict[tuple, "Listing"] = {}
    duplicate_groups = []
    unresolved = []
    skipped_dead_on_arrival = []

    cur = conn.execute(
        "SELECT id, county, parcel_id, doc FROM listings WHERE source=?", (SLUG,))
    by_key: dict[tuple, list[tuple]] = {}
    by_parcel: dict[str, list[tuple]] = {}
    for lid, county, parcel_id, doc in cur:
        pkey = _normalize_parcel(parcel_id)
        key = ((county or "").strip().casefold(), pkey)
        by_key.setdefault(key, []).append((lid, doc))
        by_parcel.setdefault(pkey, []).append((lid, doc))

    for li in fresh:
        if not li.county:
            # no county at all (muni-office reading with no county-office sibling in this
            # fetch): only safe to proceed if exactly one existing board row already carries
            # this parcel under SOME county -- never invent one, never add a county-less row.
            pcands = by_parcel.get(_normalize_parcel(li.parcel_id), [])
            if len(pcands) != 1:
                unresolved.append({"parcel_id": li.parcel_id, "existing_matches": len(pcands)})
                continue
            cands = pcands
        else:
            key = ((li.county or "").strip().casefold(), _normalize_parcel(li.parcel_id))
            cands = by_key.get(key, [])
        if not cands:
            # A parcel never before on the board, read as already terminal (redeemed/
            # completed): this is not a new lead, it is a case that was already dead the
            # first time this script ever saw it. Report it, never add it as a board row
            # (owner directive 2026-12-22, on top of zacchaeus.py's own dropped-dead-rows
            # fix -- that fix only stops an EXISTING row from being orphaned; it cannot by
            # itself know whether a parcel is new, since a bare scraper has no board state).
            if (li.auction_status or "").lower() in TERMINAL_AUCTION_STATUSES:
                skipped_dead_on_arrival.append({
                    "county": li.county, "parcel_id": li.parcel_id,
                    "auction_status": li.auction_status,
                })
                continue
            key2 = ((li.county or "").strip().casefold(), _normalize_parcel(li.parcel_id))
            existing = new_rows_by_key.get(key2)
            if existing is not None:
                # Same parcel, same county, seen twice in THIS fetch with no board row yet --
                # the grid lists one taxing authority's reading and the municipal office's
                # reading of the SAME sale as two rows (the Robeson/Lumberton, Richmond/Ellerbe
                # pattern that produced VM3's two duplicate-identity new-row pairs 2026-12-22,
                # the new-row counterpart to the existing-row "Guilford 92526 pattern" this
                # module's docstring already names). One board row, carrying both taxing units,
                # not two identical rows -- merge here instead of letting append_new_rows()
                # insert both in the same batch (it only dedupes against rows already ON the
                # board, never against siblings in its own call).
                offices = existing.raw.setdefault("zls", {}).setdefault(
                    "tax_offices", [existing.raw["zls"].get("tax_office")])
                new_office = (li.raw.get("zls") or {}).get("tax_office")
                if new_office and new_office not in offices:
                    offices.append(new_office)
                continue
            new_rows_by_key[key2] = li
            new_rows.append(li)
            continue
        if len(cands) > 1:
            duplicate_groups.append({
                "county": li.county, "parcel_id": li.parcel_id,
                "board_ids": [c[0] for c in cands],
            })
            # Still patch each matching row -- a duplicate-identity group doesn't mean the
            # live data shouldn't reach the board, only that the GROUP needs a human's
            # merge decision separately (see this script's own module docstring).
        for lid, doc in cands:
            d = json.loads(doc)
            patch: dict = {}
            for field in _PATCH_FIELDS:
                old = d.get(field)
                new = getattr(li, field)
                if _iso(old) != _iso(new) and new is not None:
                    patch[field] = new
            raw_patch = {}
            old_raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
            for block in ("zls", "upset_bid"):
                if li.raw.get(block) != old_raw.get(block):
                    raw_patch[block] = li.raw.get(block)
            if patch or raw_patch:
                updates.append({
                    "id": lid, "_expect_key": None,  # filled in by caller with live dedupe_key
                    "fields": patch, "raw": raw_patch,
                    "old": {f: d.get(f) for f in patch}, "county": li.county,
                    "parcel_id": li.parcel_id,
                })

    return {"updates": updates, "new_rows": new_rows, "duplicate_groups": duplicate_groups,
            "unresolved": unresolved, "skipped_dead_on_arrival": skipped_dead_on_arrival}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, type=Path, help="Grid rows JSON file")
    ap.add_argument("--db", required=True, type=Path, help="board.db path")
    ap.add_argument("--apply", action="store_true", help="Actually write (default: dry run)")
    ap.add_argument("--undo-file", type=Path, help="Where to write the undo log (required with --apply)")
    args = ap.parse_args()

    if args.apply and not args.undo_file:
        ap.error("--apply requires --undo-file")

    rows = load_grid_rows(args.input)
    fresh, tax_office_pairs = fresh_listings(rows)
    print(f"grid rows: {len(rows)}  parsed into live listings: {len(fresh)}")
    print(f"county+town-office pairs for one parcel (county backfilled, never dropped): "
          f"{len(tax_office_pairs)}")
    for p in tax_office_pairs:
        print(f"  PAIR parcel={p['parcel_id']} county={p['resolved_county']} "
              f"county_office={p['county_office']!r} muni_office={p['muni_office']!r}")

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=1")
    plan = plan_corrections(fresh, conn)
    conn.close()

    print(f"existing rows to UPDATE: {len(plan['updates'])}")
    print(f"brand-new rows to ADD: {len(plan['new_rows'])}")
    print(f"duplicate-identity groups (reported, not merged): {len(plan['duplicate_groups'])}")
    print(f"unresolved (no county, not added, needs the missing county-office reading): "
          f"{len(plan['unresolved'])}")
    for u in plan["unresolved"]:
        print(f"  UNRESOLVED parcel={u['parcel_id']} existing_board_matches={u['existing_matches']}")
    print(f"skipped (already dead, never on the board -- not added as a new lead): "
          f"{len(plan['skipped_dead_on_arrival'])}")
    for s in plan["skipped_dead_on_arrival"]:
        print(f"  SKIPPED county={s['county']} parcel={s['parcel_id']} "
              f"status={s['auction_status']}")
    for g in plan["duplicate_groups"]:
        print(f"  DUPLICATE: county={g['county']} parcel={g['parcel_id']} board_ids={g['board_ids']}")

    for u in plan["updates"][:20]:
        print(f"  UPDATE id={u['id']} county={u['county']} parcel={u['parcel_id']} "
              f"fields={u['fields']} raw_blocks={list(u['raw'])}")
    for li in plan["new_rows"][:20]:
        print(f"  NEW county={li.county} parcel={li.parcel_id} sale_date={li.sale_date} "
              f"upset_bid_deadline={li.upset_bid_deadline}")

    if not args.apply:
        print("\nDRY RUN -- nothing written. Re-run with --apply --undo-file <path> to write.")
        return

    from foreclosure_scraper import board_db  # noqa: E402 (real, read-write connect)

    rw_conn = board_db.connect(args.db)
    try:
        # Re-read live dedupe_key per row right before writing, to catch any row that moved
        # or was rewritten since the dry-run read above (patch_rows_by_id's own staleness
        # guard needs the CURRENT key, not the one read minutes ago).
        patches = {}
        undo_lines = []
        for u in plan["updates"]:
            row = rw_conn.execute(
                "SELECT dedupe_key FROM listings WHERE id=?", (u["id"],)).fetchone()
            if not row:
                continue
            update = {"_expect_key": row[0]}
            for f, v in u["fields"].items():
                update[f] = v
            if u["raw"]:
                update["raw"] = u["raw"]
            patches[u["id"]] = update
            undo_lines.append({"id": u["id"], "_expect_key": row[0], "old": u["old"]})
        summary: dict = {}
        stats = board_db.patch_rows_by_id(patches, summary)
        print(f"patch result: {stats}")

        new_stats = board_db.append_new_rows(plan["new_rows"], summary)
        print(f"append result: {new_stats}")

        args.undo_file.parent.mkdir(parents=True, exist_ok=True)
        with args.undo_file.open("w") as f:
            for line in undo_lines:
                f.write(json.dumps(line) + "\n")
        print(f"undo file written: {args.undo_file} ({len(undo_lines)} entries)")
    finally:
        rw_conn.close()


if __name__ == "__main__":
    main()
