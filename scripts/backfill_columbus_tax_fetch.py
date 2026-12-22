#!/usr/bin/env python3
"""Columbus County NC delinquent tax backfill from Hermes's bulk webtaxpay.com fetch
(data/columbus_tax_fetch_2026-12-22.json), landed as NC:Columbus board rows under the SAME
derived-column shape nc_columbus_tax.py's own live scraper uses (raw['nc_columbus_tax'],
multi_year_delinquent_tax, two_year_delinquent, tax_aging_surfaced) -- so the existing
tax-intake-guard / distress_score scoring picks it up exactly like a live scrape would,
including the one-year retype and the 5+ years caution label; no custom labeling here.

GROUPING: by (parcel map-number, account) -- NOT bare parcel_id. Columbus can reassess a
property under a new account while the map number stays the same (see docs/HANDOFF.md's
nc_columbus_tax aggregation-bug note, parcel 93422). parcel_id on the Listing stays the bare
map number when it is the file's only account for that map (matches the live scraper's own
identity scheme); when a map number carries >1 account this run, parcel_id gets an
account-number suffix to keep the two tax histories from colliding on the board.

ATTACH VS NEW: before landing anything, each (parcel,account) pair is checked against every
existing NC:Columbus board row for a normalized-owner match (name_normalize.match_owner,
exact/strong only) AND an address-text overlap against Hermes's own property_desc. A match
means patch the EXISTING row (web_artifact.patch_existing_rows, raw merge) instead of adding
a new one, and record the map-number/account -> existing parcel_id crosswalk the match
learned, directly in the patched row's raw. Everything else lands as a new row via
run_scoped_scrapers.apply_rows_streaming, same undo-file/board_lock pattern as the Avalon
Burke/Cleveland backfill.

Dry run by default; --apply lands it.

  .venv/bin/python3 scripts/backfill_columbus_tax_fetch.py
  .venv/bin/python3 scripts/backfill_columbus_tax_fetch.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import tax_calendar  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402
from foreclosure_scraper.name_normalize import match_owner, normalize_name  # noqa: E402
from foreclosure_scraper.scrapers.counties_nc.nc_columbus_tax import (  # noqa: E402
    _build_multi_year_block, _build_two_year_block, _build_tax_aging_surfaced,
)

def _resolve_board_db() -> Path:
    """Same marker file web_artifact's BOARD_DB-routed machines use -- VM3's board.db is
    NOT under its repo root (it's /home/opc/board.db, not .../foreclosure-scraper/board.db),
    so a hardcoded ROOT/"board.db" is wrong there even though it happens to be right on
    this Mac."""
    marker = ROOT / ".board_db_path"
    if marker.exists():
        p = marker.read_text().strip()
        if p:
            return Path(p)
    env = os.environ.get("BOARD_DB")
    if env:
        return Path(env)
    return ROOT / "board.db"


FILE = ROOT / "data" / "columbus_tax_fetch_2026-12-22.json"
DB = _resolve_board_db()
SOURCE = "counties_nc.nc_columbus_tax"
RAW_KEY = "nc_columbus_tax"
COUNTY = "Columbus"
ENTRY_URL = "https://secure.webtaxpay.com/?county=columbus&state=NC"

_WORD = re.compile(r"[A-Z0-9]+")


def _addr_tokens(s):
    if not s:
        return set()
    return set(_WORD.findall(str(s).upper()))


def _addr_overlap(a_tokens, b_tokens) -> bool:
    if not a_tokens or not b_tokens:
        return False
    nums_a = {t for t in a_tokens if t.isdigit() and len(t) >= 2}
    nums_b = {t for t in b_tokens if t.isdigit() and len(t) >= 2}
    if nums_a & nums_b:
        words_a, words_b = a_tokens - nums_a, b_tokens - nums_b
        if (words_a & words_b) or (not words_a and not words_b):
            return True
    return len((a_tokens - nums_a) & (b_tokens - nums_b)) >= 2


def _load_existing_columbus_rows():
    """(state='NC', county='Columbus') rows, each as {dedupe_key, owner, addr_tokens, source}."""
    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA query_only = 1;")
    cur = conn.cursor()
    cur.execute("SELECT dedupe_key, source, parcel_id, doc FROM listings WHERE state='NC' AND county='Columbus'")
    rows = cur.fetchall()
    conn.close()
    out = []
    for dedupe_key, source, existing_parcel_id, doc_json in rows:
        d = json.loads(doc_json)
        owner = d.get("owner_name")
        out.append({
            "dedupe_key": dedupe_key, "source": source, "owner": owner,
            "parcel_id": existing_parcel_id,
            "owner_norm": normalize_name(owner),
            "addr_tokens": _addr_tokens(d.get("street_address")) | _addr_tokens(d.get("legal_description")),
        })
    return out


def _build_owner_token_index(existing_rows):
    """distinctive owner tokens -> list of existing_rows indices, for a hash-join instead of
    an O(file_rows * existing_rows) match_owner scan."""
    from foreclosure_scraper.name_normalize import distinctive_tokens
    idx: dict[str, list[int]] = defaultdict(list)
    for i, ex in enumerate(existing_rows):
        for tok in distinctive_tokens(ex["owner"]):
            idx[tok].append(i)
    return idx


def _has_real_given_name(owner) -> bool:
    """False when the name carries no real given-name token once titles, suffixes,
    boilerplate ('HEIRS', 'ESTATE', ...) and bare initials are stripped -- match_owner's
    'exact' tier treats lone initials AND that boilerplate as noise (by design, for
    'SANDRA L' vs 'SANDRA D'), which means two DIFFERENT people who share a surname and
    give only initials plus '(HEIRS)' (common in heir/estate rows, e.g. 'STACKHOUSE A M'
    vs 'STACKHOUSE C N (HEIRS)' -- core_tokens() reduces BOTH to just ['STACKHOUSE']) can
    read as 'exact'. Found live in this file's own attach pass; a match where NEITHER side
    clears this bar (surname plus >=1 real token) is rejected regardless of match_owner's
    verdict."""
    from foreclosure_scraper.name_normalize import core_tokens
    return len(core_tokens(owner)) >= 2


def find_attach_match(owner, desc_tokens, existing_rows, owner_idx):
    from foreclosure_scraper.name_normalize import distinctive_tokens
    seen = set()
    for tok in distinctive_tokens(owner):
        for i in owner_idx.get(tok, ()):
            if i in seen:
                continue
            seen.add(i)
            ex = existing_rows[i]
            if match_owner(owner, ex["owner"]) in ("exact", "strong"):
                if not (_has_real_given_name(owner) or _has_real_given_name(ex["owner"])):
                    continue  # both sides are bare-initial-only -- surname-only coincidence
                if desc_tokens and _addr_overlap(desc_tokens, ex["addr_tokens"]):
                    return ex
    return None


def build_groups(data):
    """(parcel, account) -> {owner, by_year, desc}."""
    desc_by_acct: dict[tuple, str] = {}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for b in data["bills"]:
        key = (b.get("parcel"), b.get("account"))
        groups[key].append(b)
        d = (b.get("property_desc") or "").strip()
        if d and key not in desc_by_acct:
            desc_by_acct[key] = d
    return groups, desc_by_acct


def parcel_id_for(parcel_map: str, account: str, map_account_counts: dict[str, int]) -> str:
    if map_account_counts.get(parcel_map, 1) <= 1:
        return parcel_map
    return f"{parcel_map}-{account}"


def source_blocks(by_year: list[dict], parcel_id: str) -> dict:
    """parcel_id must be the LANDING row's own identity (the new Listing's parcel_id, or the
    existing row's parcel_id when patching) -- tax_binding.BLOCK_PARCEL_FIELDS['multi_year_
    delinquent_tax'] = ('parcel_key',) compares this against the row's real parcel_id to decide
    the block is the row's OWN record; an empty/wrong value here reads as 'no_evidence' and
    scrub_unbound_tax() silently removes the block on the very next pass (found live: passing
    '' here made 5850 of 9579 rows' multi_year_delinquent_tax vanish right after landing)."""
    years_set = {b["tax_year"] for b in by_year if b.get("tax_year") is not None}
    years = sorted(years_set)
    matured = tax_calendar.completed_delinquent_years(years, "NC", COUNTY)
    total_due = round(sum(b.get("amount_due") or 0 for b in by_year), 2)
    source_block = {
        "by_year": sorted(by_year, key=lambda x: x.get("tax_year") or 0, reverse=True),
        "years_unpaid": years or None,
        "years_delinquent": len(matured),
        "unpaid_bill_years": len(years),
        "oldest_year": years[0] if years else None,
        "total_due": total_due if total_due else None,
        "is_two_year_plus": len(matured) >= 2,
    }
    raw = {RAW_KEY: source_block}
    multi_year = _build_multi_year_block(parcel_id, by_year, COUNTY)
    if multi_year:
        raw["multi_year_delinquent_tax"] = multi_year
    raw["two_year_delinquent"] = _build_two_year_block(by_year, COUNTY)
    aging = _build_tax_aging_surfaced(by_year, COUNTY)
    if aging:
        raw["tax_aging_surfaced"] = aging
    return raw, total_due, matured


def bucket_of(n_matured: int) -> str:
    if n_matured == 0:
        return "not_due_or_one_incomplete"
    if n_matured == 1:
        return "one_year"
    if n_matured <= 4:
        return "two_to_four"
    return "five_plus"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="land the rows; default is dry-run only")
    args = ap.parse_args()

    with open(FILE) as f:
        data = json.load(f)

    groups, desc_by_acct = build_groups(data)
    map_account_counts = Counter(k[0] for k in groups)

    print(f"loaded: {len(groups)} (parcel,account) pairs from {len(data['bills'])} bills")

    existing_rows = _load_existing_columbus_rows()
    owner_idx = _build_owner_token_index(existing_rows)
    print(f"existing NC:Columbus rows checked for attach: {len(existing_rows)}")

    new_listings: list[Listing] = []
    # dedupe_key -> accumulated (pmap, account, owner, bills, matched_source) -- collected
    # across ALL matching pairs FIRST, so two different tax accounts matching the SAME
    # existing row combine into one raw block instead of the second overwriting the first's
    # (found live: 107 pairs matched only 80 distinct existing rows on the first pass, which
    # silently dropped 27 pairs' tax data under a naive per-pair {**prev, **raw} merge).
    attach_targets: dict[str, list[tuple]] = defaultdict(list)
    attach_examples = []
    new_examples = []
    buckets = Counter()
    total_owed = 0.0

    for (pmap, account), bills in groups.items():
        owner = None
        for b in bills:
            if b.get("owner"):
                owner = b["owner"]
                break
        by_year = [{"tax_year": b.get("tax_year"), "amount_due": b.get("balance_due"),
                    "bill_number": b.get("bill_number")} for b in bills]
        years_for_bucket = sorted({b["tax_year"] for b in by_year if b.get("tax_year") is not None})
        matured = tax_calendar.completed_delinquent_years(years_for_bucket, "NC", COUNTY)
        total_due = round(sum(b.get("amount_due") or 0 for b in by_year), 2)
        total_owed += total_due or 0.0
        buckets[bucket_of(len(matured))] += 1

        desc = desc_by_acct.get((pmap, account), "")
        match = find_attach_match(owner, _addr_tokens(desc), existing_rows, owner_idx)

        if match:
            attach_targets[match["dedupe_key"]].append(
                (pmap, account, owner, by_year, match["source"], match["parcel_id"]))
            if len(attach_examples) < 10:
                attach_examples.append({
                    "map": pmap, "account": account, "owner": owner, "desc": desc,
                    "matched_dedupe_key": match["dedupe_key"],
                    "matched_source": match["source"], "matched_owner": match["owner"],
                })
        else:
            latest = max(bills, key=lambda b: b.get("tax_year") or 0)
            pid = parcel_id_for(pmap, account, map_account_counts)
            raw, _, _ = source_blocks(by_year, pid)
            raw[RAW_KEY]["columbus_map_number"] = pmap
            raw[RAW_KEY]["columbus_account"] = account
            li = Listing(
                source=SOURCE, source_url=ENTRY_URL, listing_type=ListingType.TAX_LIEN,
                property_kind=PropertyKind.UNKNOWN, street_address=latest.get("property_desc"),
                county=COUNTY, state="NC", parcel_id=pid, owner_name=owner,
                tax_value=total_due if total_due else None, raw=raw,
            )
            new_listings.append(li)
            if len(new_examples) < 10:
                new_examples.append({"map": pmap, "account": account, "owner": owner,
                                      "parcel_id": pid, "years_matured": len(matured),
                                      "total_due": total_due})

    # Build ONE combined patch per existing row, from every (map,account) pair that matched
    # it -- combining their by_year lists before deriving the raw blocks, instead of
    # deriving per-pair and letting a later pair's nc_columbus_tax block clobber an earlier
    # one's.
    patches: dict[str, dict] = {}
    attach_pair_count = 0
    for dedupe_key, entries in attach_targets.items():
        combined_by_year: list[dict] = []
        crosswalk = []
        existing_pid = entries[0][5]  # same dedupe_key -> same existing row -> same parcel_id
        for pmap, account, owner, by_year, matched_source, _existing_pid in entries:
            combined_by_year.extend(by_year)
            crosswalk.append({"map_number": pmap, "account": account, "owner": owner})
            attach_pair_count += 1
        raw, _, _ = source_blocks(combined_by_year, existing_pid)
        raw["columbus_map_account_crosswalk"] = crosswalk
        patches[dedupe_key] = {"raw": raw}

    print()
    print(f"attach: {attach_pair_count} (map,account) pairs patched onto {len(patches)} "
          f"distinct existing rows ({attach_pair_count - len(patches)} rows received more "
          f"than one matched tax account, combined into one raw block each)")
    print(f"new rows: {len(new_listings)}")
    print(f"total owed across all {len(groups)} pairs: ${round(total_owed, 2):,.2f}")
    print(f"bucket breakdown (NC rule): {dict(buckets)}")
    print()
    print("=== hand-check: 10 attach examples ===")
    for e in attach_examples:
        print(" ", e)
    print()
    print("=== hand-check: 10 new-row examples ===")
    for e in new_examples:
        print(" ", e)

    if not args.apply:
        print()
        print("DRY RUN ONLY -- nothing written. Re-run with --apply to land.")
        return 0

    undo_dir = ROOT / "data" / "undo"
    undo_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    undo_path = undo_dir / f"columbus_tax_fetch_{stamp}.json"
    undo_path.write_text(json.dumps({
        "at": stamp,
        "new_dedupe_keys": sorted({li.dedupe_key() for li in new_listings}),
        "patched_dedupe_keys": sorted(patches.keys()),
    }, indent=2))
    print(f"undo file written: {undo_path}")

    sys.path.insert(0, str(ROOT / "scripts"))
    from run_scoped_scrapers import apply_rows_streaming  # noqa: E402
    from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

    with board_lock(owner="backfill_columbus_tax_fetch", max_runtime=7200, wait=3600):
        new_stats = apply_rows_streaming(
            new_listings, docs_dir=ROOT / "docs", write=True, score=True,
            note="Columbus NC tax fetch backfill (Hermes bulk file): new rows")
        patch_stats = patch_existing_rows(
            patches, summary={"note": "Columbus NC tax fetch backfill: attach to existing rows"},
            docs_dir=ROOT / "docs")
    print(f"new rows applied: {json.dumps(new_stats, default=str, indent=2)}")
    print(f"patches applied: {json.dumps(patch_stats, default=str, indent=2)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
