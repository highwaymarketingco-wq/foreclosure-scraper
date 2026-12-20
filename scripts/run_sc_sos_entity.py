#!/usr/bin/env python3
"""Standalone runner for the SC Secretary of State business-entity enricher.

src/foreclosure_scraper/scrapers/national/sc_sos_entity.py is a real, working
SC SOS business-entity scraper (businessfilings.sc.gov) that solves the site's
reCAPTCHA via its audio accessibility challenge (Groq Whisper) -- the same
accessibility path a human would use, not a bypass of the visual CAPTCHA
itself. Independently re-verified live 2026-12-09 (3/5 real status rows
returned). Its real entry point, enrich_sc_sos_entity(listings), is called
from main.py's enrichment phase when SC_SOS_ENTITY=1 -- but main.py (the full
pipeline) has been dormant since August and isn't green, so that env var alone
does nothing right now. This script gives the same function a standalone,
independently-schedulable home, following the pattern already used by
scripts/backfill_mecklenburg_sos_dissolution.py (NC's SOS enricher, same
"never-checked business-defendant rows -> real live-lookup function ->
patch_existing_rows()" shape) and scripts/backfill_builder_distress.py
(streamed board read, dedupe_key()-keyed patch, board_lock() around the write
only).

CANDIDATE SELECTION mirrors what enrich_sc_sos_entity() itself filters for
internally (verified by reading the function: `if li.state != "SC": continue`
/ `is_entity(nm)` / `raw.get("sc_sos_entity")` already-checked skip) -- this
script just has to supply the same shape of Listing objects main.py's
`enriched` list would have held. Board streamed via board_stream.iter_board_
rows() (never load_board()): a probe of the first 200K rows found 21,267 SC
rows with an entity-style owner/defendant name, 0 already carrying
raw['sc_sos_entity'] (this enricher has effectively never run against the
live board). --max-candidates bounds how many such rows this script collects
into memory per invocation (a memory/latency safety valve on THIS script, not
a licence to check more entities -- the real cap on live lookups remains the
module's own SC_SOS_ENTITY_MAX, default 40, read inside enrich_sc_sos_entity()).

MAC-ONLY. The module's own docstring: "mac_only=True recommended -- residential
IP gives much better CAPTCHA solve rates than datacenter IPs." It also launches
a VISIBLE (headless=False) patchright browser, which additionally just will not
work on a headless VM. This script refuses to run on a non-Darwin host unless
--force is passed.

A REAL LIVE SCRAPE, NOT CHEAP. Each entity lookup is a real browser session
page load + (when a CAPTCHA appears) an audio-challenge round-trip to Groq
Whisper, several seconds to a couple of minutes per entity. Keep
SC_SOS_ENTITY_MAX modest for a cron-scheduled run.

THE FINAL WRITE CAN BE DEFERRED, NEVER DISCARDED. patch_existing_rows() can
refuse to run (BoardLockBusy: another writer holds the board lock past this
script's wait budget; BoardLoadTooLarge: the board's on-disk source is over
BOARD_PATCH_MAX_SOURCE_MB -- live-measured at 8,262 MB on 2026-12-19, a
documented, recurring condition on this repo, see backfill_comps.py). Since
every result here cost a real browser+CAPTCHA solve, either case caches the
already-computed patches to logs/sc_sos_entity_pending_patches.json (same
pattern as patch_vision_gemini.py's own pending-cache) instead of losing
them; the next run merges them into whatever it freshly computes and
retries the write, with no further live lookups for the cached portion.

Env controls (read inside sc_sos_entity.py itself, pass-through from this
script's own process environment -- see that module's docstring):
  SC_SOS_ENTITY_MAX       -- max distinct entity names checked per run (default 40)
  SC_SOS_ENTITY_TIMEOUT_S -- per-search patchright timeout, seconds (default 900)
  GROQ_API_KEY            -- Groq Whisper key (falls back to ~/.secrets/groq_api_key.txt)

Usage:
    python scripts/run_sc_sos_entity.py --dry-run
        # candidate-count only: NO browser launch, NO live network calls, NO writes.
    python scripts/run_sc_sos_entity.py
        # one real run (bounded by SC_SOS_ENTITY_MAX / SC_SOS_ENTITY_TIMEOUT_S).
    SC_SOS_ENTITY_MAX=5 python scripts/run_sc_sos_entity.py
        # small bounded real run (testing).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import time
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
DOCS = REPO / "docs"

# Must be set BEFORE importing sc_sos_entity.py -- its _ENABLED flag is a
# module-level constant read once at import time (same convention
# sos_agent_refresh.py uses for SOS_AGENT=1). --dry-run below still skips the
# live call entirely regardless of this.
import os  # noqa: E402
os.environ.setdefault("SC_SOS_ENTITY", "1")

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import is_entity  # noqa: E402
from foreclosure_scraper.scrapers.national.sc_sos_entity import (  # noqa: E402
    enrich_sc_sos_entity,
)
from foreclosure_scraper.sc_sos_entity_http import (  # noqa: E402
    enrich_sc_sos_entity_http,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardLoadTooLarge, BoardLockBusy, board_lock, patch_existing_rows,
)

# Live-tested 2026-12-19: patch_existing_rows() can raise BoardLoadTooLarge --
# this board's combined listings.json/listings_detail.json source was measured at
# 8,262 MB that day, well over BOARD_PATCH_MAX_SOURCE_MB's 2,300 MB ceiling (a
# documented, recurring condition on this repo -- see backfill_comps.py's own
# docstring for the same board-too-large story). Each sc_sos_entity result costs a
# REAL browser session + audio-CAPTCHA solve, so a patch that can't be written this
# run is cached here (same pattern as patch_vision_gemini.py's PENDING_CACHE_NAME)
# rather than silently discarded on a crash -- a future run (board back under the
# ceiling, or a human supervising a BOARD_PATCH_ALLOW_LARGE=1 pass) applies it with
# no further live lookups.
PENDING_CACHE_NAME = "sc_sos_entity_pending_patches.json"


def _pending_cache_path(repo: Path) -> Path:
    return repo / "logs" / PENDING_CACHE_NAME


def _load_pending_cache(repo: Path) -> dict[str, dict]:
    """Previously-computed, not-yet-applied patches from a run that hit
    BoardLoadTooLarge. Never raises: a missing, unreadable or malformed cache is
    treated as empty (the cache is a pure optimization/safety-net, never a source
    of truth this script depends on)."""
    path = _pending_cache_path(repo)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return {}
    patches = data.get("patches") if isinstance(data, dict) else None
    return patches if isinstance(patches, dict) else {}


def _save_pending_cache(repo: Path, patches: dict[str, dict]) -> None:
    """Persist `patches` (same shape patch_existing_rows() takes) so a future run
    can retry them without re-doing the live browser+CAPTCHA work. Written
    atomically (tmp file + rename) so a crash mid-write can't leave a torn cache."""
    path = _pending_cache_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "count": len(patches),
               "patches": patches}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False))
    tmp.replace(path)


def _clear_pending_cache(repo: Path) -> None:
    try:
        _pending_cache_path(repo).unlink()
    except FileNotFoundError:
        pass

# Identity fields dedupe_key() needs, same set backfill_builder_distress.py uses.
_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")
_LIGHT_FIELDS = _IDENTITY_FIELDS + ("owner_name", "defendant", "source")


def _dedupe_key(li: Listing) -> Optional[str]:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _collect_candidates(limit: Optional[int], max_candidates: int) -> tuple[list[Listing], list[Optional[str]], int, int, int]:
    """Stream the board once; return (candidate Listings, their dedupe keys,
    rows scanned, SC rows seen, SC-entity rows seen) -- same streamed-read
    shape as backfill_builder_distress.py / backfill_mecklenburg_sos_dissolution.py.

    A candidate: state == SC, owner_name/defendant reads as an entity name
    (name_normalize.is_entity(), the SAME check enrich_sc_sos_entity() applies
    internally), and raw doesn't already carry sc_sos_entity. Collection stops
    once max_candidates rows are gathered (a safety valve on THIS script's own
    memory/scan time, independent of SC_SOS_ENTITY_MAX)."""
    rows: list[Listing] = []
    keys: list[Optional[str]] = []
    scanned = 0
    sc_total = 0
    sc_entity = 0
    for rec in iter_board_rows(DOCS / "listings.json.gz"):
        scanned += 1
        if rec.get("state") == "SC":
            sc_total += 1
            nm = rec.get("owner_name") or rec.get("defendant") or ""
            if nm and is_entity(nm):
                raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
                if not raw.get("sc_sos_entity"):
                    sc_entity += 1
                    if len(rows) < max_candidates:
                        li = Listing.model_construct(
                            **{k: rec.get(k) for k in _LIGHT_FIELDS},
                            raw=copy.deepcopy(raw),
                        )
                        rows.append(li)
                        keys.append(_dedupe_key(li))
        if limit and scanned >= limit:
            break
    return rows, keys, scanned, sc_total, sc_entity


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="Candidate-count only: no browser launch, no live network "
                         "calls, no writes.")
    ap.add_argument("--limit", type=int, default=None,
                    help="Stop scanning the board after this many rows (testing).")
    ap.add_argument("--max-candidates", type=int, default=3000,
                    help="Cap on how many SC-entity candidate rows this script "
                         "collects into memory per invocation (default 3000). This "
                         "is NOT the live-lookup cap -- that's SC_SOS_ENTITY_MAX "
                         "(env, default 40), enforced inside enrich_sc_sos_entity() "
                         "itself.")
    ap.add_argument("--http", action="store_true",
                    help="Portable path: plain HTTP + 2Captcha visual solve "
                         "(foreclosure_scraper.sc_sos_entity_http). No browser, no "
                         "display, no Groq; runs on any host incl. headless VMs. "
                         "Needs a 2Captcha key (~$0.003 per solve, one token serves "
                         "many names). Bypasses the Darwin-only guard.")
    ap.add_argument("--force", action="store_true",
                    help="Run even on a non-Darwin host. The module's own docstring "
                         "recommends mac_only (residential IP = better CAPTCHA solve "
                         "rate) and it launches a visible (headless=False) browser, "
                         "which needs a real display regardless.")
    args = ap.parse_args()

    if sys.platform != "darwin" and not args.force and not args.http:
        print(f"refusing to run on {sys.platform!r} -- this scraper is mac_only "
              f"(residential IP for CAPTCHA solve rate + needs a visible browser "
              f"display). Pass --force to override.")
        return 1

    print("pass 1/2: streaming the board for SC entity-owned candidates "
          "without raw['sc_sos_entity'] yet...")
    rows, keys, scanned, sc_total, sc_entity = _collect_candidates(
        args.limit, args.max_candidates)

    print(f"scanned {scanned:,} board rows")
    print(f"SC rows: {sc_total:,}")
    print(f"  SC entity-owned rows never checked by sc_sos_entity: {sc_entity:,}")
    print(f"  collected into memory this run (--max-candidates={args.max_candidates:,}): "
          f"{len(rows):,}")

    if args.dry_run:
        print("\n--dry-run: no browser launch, no live network calls, nothing written.")
        for li in rows[:10]:
            print("  candidate:", li.owner_name or li.defendant)
        return 0

    cached_patches = _load_pending_cache(REPO)
    if cached_patches:
        print(f"\n{len(cached_patches):,} already-computed patch(es) cached from a prior run "
              f"that hit BoardLoadTooLarge -- will retry them this run, no live lookups needed.")

    if not rows and not cached_patches:
        print("\nno candidates found -- nothing to check.")
        return 0

    stats: dict = {}
    patches: dict[str, dict] = {}
    if rows:
        before = [copy.deepcopy(li.raw.get("sc_sos_entity")) for li in rows]

        print(f"\npass 2/2: running enrich_sc_sos_entity() on {len(rows):,} candidate rows "
              f"(SC_SOS_ENTITY_MAX={os.environ.get('SC_SOS_ENTITY_MAX', '40')} distinct "
              f"entity names this run, SC_SOS_ENTITY_TIMEOUT_S="
              f"{os.environ.get('SC_SOS_ENTITY_TIMEOUT_S', '900')}s/search)...", flush=True)
        _enrich = enrich_sc_sos_entity_http if args.http else enrich_sc_sos_entity
        stats = asyncio.run(_enrich(rows))
        print(f"\nenrich_sc_sos_entity: {stats}")

        # Diff + patch -- same pattern as backfill_builder_distress.py: only rows whose
        # sc_sos_entity actually changed get a patch, keyed by dedupe_key(), skipping any
        # key this batch could not uniquely resolve.
        key_counts: dict[str, int] = {}
        for k in keys:
            if k is not None:
                key_counts[k] = key_counts.get(k, 0) + 1

        collisions = 0
        for li, key, b4 in zip(rows, keys, before):
            after = li.raw.get("sc_sos_entity") if isinstance(li.raw, dict) else None
            if after == b4:
                continue
            if key is None:
                continue
            if key_counts.get(key, 0) > 1:
                collisions += 1
                continue
            patches[key] = {"raw": {"sc_sos_entity": after}}

        print(f"patches staged this run: {len(patches):,} "
              f"(dropped as dedupe_key collisions: {collisions:,})")

    # This run's fresh results win on key collision with the cache (a row could in
    # principle get re-checked while an older cached result for it is still unapplied).
    combined_patches = {**cached_patches, **patches}
    if not combined_patches:
        print("no changes to write.")
        return 0

    try:
        with board_lock(REPO, owner="run_sc_sos_entity", wait=3600, poll=10):
            result = patch_existing_rows(
                combined_patches,
                {"run_sc_sos_entity": f"n={len(combined_patches)}, checked={stats.get('checked')}, "
                                      f"found={stats.get('found')}, distress={stats.get('distress')}"},
                docs_dir=DOCS)
    except BoardLockBusy as exc:
        # Same reasoning as the BoardLoadTooLarge handler below: these results cost a REAL
        # browser session + audio-CAPTCHA solve each, so cache rather than lose them just
        # because another writer held the lock past our wait budget.
        _save_pending_cache(REPO, combined_patches)
        print(f"{exc} -- cached {len(combined_patches):,} already-computed result(s) to "
              f"{_pending_cache_path(REPO)} instead of losing them; a future run retries "
              f"the write with no further live lookups.")
        return 1
    except BoardLoadTooLarge as exc:
        # The write itself refused -- cost is proportional to the EXISTING board's total
        # size, not to len(combined_patches) (same reasoning patch_vision_gemini.py's own
        # BoardLoadTooLarge handler documents). Each of these results cost a REAL browser
        # session + audio-CAPTCHA solve, so cache rather than discard them on a crash.
        _save_pending_cache(REPO, combined_patches)
        print(f"board too large to patch right now ({exc}); cached {len(combined_patches):,} "
              f"already-computed result(s) to {_pending_cache_path(REPO)} instead of "
              f"discarding them. A future run (board back under the ceiling, or a supervised "
              f"BOARD_PATCH_ALLOW_LARGE=1 pass) applies them with no further live lookups.")
        return 2
    print(f"patch_existing_rows: {result}")
    _clear_pending_cache(REPO)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
