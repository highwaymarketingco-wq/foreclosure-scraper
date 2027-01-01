"""Daily FRESHNESS refresh of the browserless (plain HTTP/JSON) inventory sources.

RESTRUCTURED 2026-12-22 (same lock-scoping class of fix as run_daily_vision.sh's/
lrcpwa_refresh.py's 2026-12-22 rewrites; see docs/BOARD_DB.md). Two separate problems,
fixed together because the second was found while fixing the first:

1. LOCK SCOPE. This script never took its own board lock -- it relied entirely on
   run_daily_vision.sh's wrapper-level board_lock_acquire(), which held the lock across
   this script's WHOLE old run: load_board() (full ~1M-row board into Listing objects),
   the network scrape, the merge, and write_artifact(). That is exactly the anti-pattern
   vision's and lrcpwa's 2026-12-22 fixes removed elsewhere: an external-API-calling phase
   has no business sitting on the one lock every other board writer on this Mac needs.
   Confirmed from logs/job_events.jsonl: 86 "dailyvision" job records going back to
   2026-09-21 (the file's start) include ZERO successful runs -- 24 skipped_lock (another
   writer already held the board when this job's turn came, so it never even started) and
   62 failed with api_rc=1 (this script's own load_board() call hitting BoardLoadTooLarge
   against the now ~11GB board). Fixed the same way as vision/lrcpwa: NO lock during the
   scrape, and NO load_board()/write_artifact() full-board round-trip at all -- the existing
   board is streamed ONCE (board_stream.iter_board_rows(), DB-routed when board.db routes
   -- see board_stream.iter_board_rows()'s own docstring), keeping ONLY the rows whose
   source this script manages (~7,200 of ~1,000,000+: everything else streams past
   untouched, never built into a Listing, never held in memory). The short final write
   goes through web_artifact.patch_existing_rows()/append_new_rows() (indexed, targeted;
   no exclusive hold needed once board.db routes -- same reasoning patch_vision_gemini.py's
   2026-09-30 rewrite already relies on), wrapped in a SHORT board_lock() that only covers
   that one call, with a generous wait (absorbs brief contention instead of refusing
   outright) and a graceful, clearly-logged skip on BoardLockBusy (nothing is lost: the
   freshness bookkeeping recomputes fresh from the scrape next run). run_daily_vision.sh's
   own wrapper-level board_lock_acquire()/release() pair -- which existed ONLY to cover
   this script's old full-board span -- is removed in the same commit; this script and
   patch_vision_gemini.py now each take their own short lock, nothing pre-acquires on their
   behalf.

2. SCOPE is explicit "freshness," not "re-grade/re-score the whole board." The old script
   also fully re-graded, re-scored (score_board), and recomputed equity/derived-signals/
   data-quality for the WHOLE merged set on every run. Those are population-aware passes --
   score_board's tiers are relative to the full board's distribution, which this script no
   longer loads (by design, to stop the OOM/BoardLoadTooLarge failure) -- so running them
   over only the ~7,200-row daily-managed subset would be wrong, not just redundant with
   the weekly crawl that already does them properly. Dropped here, disclosed, not silently
   lost: per-row _regrade() (pure compute from the row's own fields, same as a row gets
   when it first lands anywhere else) is kept for genuinely NEW rows this script adds.

3. STATUS, not deletion. A listing absent from today's pull used to be silently DROPPED
   from the board after MISS_LIMIT consecutive pulls -- gone, no trace. Replaced with
   raw["listing_status"] = "no_longer_listed" (kept on the board, flagged) once a row has
   gone unconfirmed for its source's day-threshold (REFRESH_DELIST_DAYS*, below) SINCE this
   tracking mechanism first started watching it (raw["refresh_tracking_started"]) -- never
   from the old, possibly months-stale last_seen, which would mass-flag everything on the
   very first real run (every one of the ~7,200 rows was already 60-96 days "stale" simply
   because this pipeline has never successfully run, not because they are actually gone).
   REFRESH_APPLY_STATUS=1 is required to actually WRITE the flip; otherwise (the default)
   the freshness bookkeeping (last_seen, refresh_misses, refresh_tracking_started) still
   applies normally, but the no_longer_listed counts are only ever printed/counted
   ("would_delist"), never written -- see docs note "daily API refresh: freshness rewrite,
   2026-12-22" for why this stays off until a dry run + a hand-read of real rows confirms
   the per-source day thresholds.

SOURCES (2026-12-22). national.hud_homestore permanently excluded (owner-confirmed
out-of-scope source, see docs/DPA_LEAD_RULES.md and memory). national.sc_public_index is
scraped for CHARLESTON ONLY here, via its already-exported plain-HTTP curl-cffi path
(_curl_search_county("charleston")) -- the other 44 SC counties need a headed,
undetected-Chrome session to pass an F5 WAF challenge, which is a stealth-browser flow
out of scope for a "browserless daily refresh" (confirmed live 2026-12-22: Charleston's
plain-HTTP path still works, 59 real cases; the 44-county nodriver path is untouched,
unchanged, and never invoked from here). sc_public_index.py itself is not modified.
national.irs_treasury, reo.treasury_seized, reo.usda_rd show 0 rows on the board today,
but all three are live, working, plain-HTTP scrapers (confirmed via a direct dry fetch of
each, 2026-12-22: treasury_seized genuinely has 0 current inventory right now, usda_rd
found 1 real SC listing, irs_treasury found 18 ads) -- the 0-row count on the board is a
symptom of THIS script never having successfully written anything in 3+ months, not of
the sources being dead. Kept.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers._registry import all_scrapers
from foreclosure_scraper.dedupe import dedupe
from foreclosure_scraper.valuation import calc as vcalc
from foreclosure_scraper.valuation import grading as vgrade
from foreclosure_scraper.web_artifact import (
    BoardLockBusy, append_new_rows, board_lock, patch_existing_rows,
)

try:
    from foreclosure_scraper.new_listings import mark_new_listings
except Exception:  # pragma: no cover - optional
    mark_new_listings = None

REPO = Path(__file__).resolve().parent.parent

# Confirmed plain-HTTP/JSON sources (national.hud_homestore permanently excluded,
# owner 2026-12-22 -- see this module's own docstring). The requires_render flag isn't
# reliably set on every scraper (some browser scrapers default it to False), so the
# browserless ones are still named outright rather than trusted from that flag.
DEFAULT_SLUGS = {
    "national.fannie_homepath", "national.foreclosure_dot_com",
    "national.freddie_homesteps", "national.realtor_foreclosures",
    "national.homeharvest", "national.distressed",
    "reo.vrm_va_reo", "reo.usda_rd", "reo.treasury_seized",
    "national.tranzon", "national.williams", "national.irs_treasury",
}

#: sc_public_index's own slug and its judgment-lien twin (see sc_public_index.py's
#: JUDGMENT_LIEN_SOURCE) -- both can come out of the Charleston-only lane below.
SC_PI_SLUG = "national.sc_public_index"
SC_PI_JUDGMENT_SLUG = "national.sc_public_index.judgment_lien"

#: Every source this script's freshness bookkeeping (last_seen / refresh_misses /
#: no_longer_listed) ever touches a prior row for.
TRACKED_SOURCES = DEFAULT_SLUGS | {SC_PI_SLUG, SC_PI_JUDGMENT_SLUG}

HEALTHY_MIN = 3
#: Run-level circuit breaker: if this fraction (or more) of attempted sources hard-error
#: (exception raised, not just a thin pull), abort before touching the board at all --
#: same spirit as enrichment_vision.py's _ErrorRateMonitor, sized to source-level
#: granularity (a handful of sources per run, not per-call heartbeats).
ERROR_RATE_STOP = float(os.environ.get("REFRESH_ERROR_RATE_STOP", "0.5"))
ERROR_RATE_MIN_ATTEMPTS = int(os.environ.get("REFRESH_ERROR_RATE_MIN_ATTEMPTS", "4"))

#: Calendar days a source's row can go unconfirmed (since tracking started watching it)
#: before it is eligible to be flagged "no_longer_listed". A STARTING default, not yet
#: tuned per source -- there is no real day-over-day presence history yet (this script has
#: never successfully run), so there is nothing to tune it against until it has run daily
#: for a couple of weeks. REFRESH_DELIST_DAYS_<SLUG_UPPER_WITH_UNDERSCORES> overrides one
#: source; REFRESH_DELIST_DAYS overrides the default for every source.
DEFAULT_DELIST_DAYS = int(os.environ.get("REFRESH_DELIST_DAYS", "10"))


def _delist_days_for(source: str) -> int:
    key = "REFRESH_DELIST_DAYS_" + "".join(c if c.isalnum() else "_" for c in source.upper())
    v = os.environ.get(key)
    return int(v) if v else DEFAULT_DELIST_DAYS


def _regrade(li: Listing) -> None:
    try:
        c = vcalc.compute(li)
        g = vgrade.grade(li, c)
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw["calc"] = vcalc.to_dict(c)
        li.raw["grade"] = vgrade.to_dict(g)
    except Exception:
        pass


def _stream_prior(docs: Path, sources: set[str]) -> list[Listing]:
    """Stream the board ONCE; keep only rows whose source is in `sources` as Listing
    objects. Everything else streams past and is dropped immediately -- never built into a
    Listing, never held in memory. Mirrors run_pending_signal_enrichers.py's _light_rows(),
    scoped to a source filter instead of every row (see this module's own docstring)."""
    from foreclosure_scraper.board_stream import iter_board_rows
    out: list[Listing] = []
    dropped = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if rec.get("source") not in sources:
            continue
        try:
            out.append(Listing.model_validate(rec))
        except Exception:  # noqa: BLE001 - a malformed daily-managed row is simply skipped
            dropped += 1
    if dropped:
        print(f"[{time.strftime('%H:%M:%S')}] dropped {dropped} malformed daily-managed "
              f"row(s) while streaming", flush=True)
    return out


async def _fetch_browserless(allow: set[str]) -> tuple[list[Listing], dict[str, int], dict[str, str]]:
    scrapers = [s for s in all_scrapers() if s.slug in allow]

    async def run(s):
        try:
            return s.slug, await s.safe_run(), None
        except Exception as exc:  # noqa: BLE001 - one dead source must not stop the rest
            return s.slug, [], f"{type(exc).__name__}: {str(exc)[:160]}"

    results = await asyncio.gather(*(run(s) for s in scrapers))
    fresh: list[Listing] = []
    by_src: dict[str, int] = {}
    errors: dict[str, str] = {}
    for slug, listings, err in results:
        if err:
            errors[slug] = err
            print(f"  ! {slug} failed: {err}", flush=True)
            continue
        for li in listings or []:
            if not li.source:
                li.source = slug
            fresh.append(li)
        by_src[slug] = len(listings or [])
    return fresh, by_src, errors


async def _fetch_sc_public_index_charleston() -> tuple[list[Listing], str | None]:
    """Charleston ONLY -- plain-HTTP (curl-cffi), no WAF, no browser. The other 44 SC
    counties need a headed undetected-Chrome session (F5 WAF bypass): out of scope for
    this browserless daily refresh. sc_public_index.py itself is not touched here -- this
    calls its already-exported Charleston-only search function directly, bypassing
    SCPublicIndexScraper.fetch()'s 44-county nodriver batch entirely."""
    from foreclosure_scraper.scrapers.national.sc_public_index import (
        SCPublicIndexScraper, _curl_search_county,
    )
    try:
        cases = await _curl_search_county("charleston")
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"
    for c in cases:
        c["_county"] = "charleston"
    listings = SCPublicIndexScraper()._to_listings(cases)
    return listings, None


#: Sources whose daily pull is a search window (one county, recent filings), so a prior
#: row that is not in it must not be counted as a miss or ever marked no_longer_listed.
SEARCH_WINDOW_SOURCES = ("national.sc_public_index",)


def _sid(li: Listing):
    """Fresh<->prior identity -- the normalized ADDRESS is the only stable one (Fannie's
    propertyUuid rotates between pulls, so case_number/source_url both change for the SAME
    property day to day). Unchanged from the pre-2026-12-22 script."""
    from foreclosure_scraper.models import _normalize_addr
    a = _normalize_addr(li.street_address or "")
    if a:
        return (li.source, "addr", a, (li.state or "").upper())
    if li.source_url and li.source_url.strip() and _url_names_one_record(li.source_url):
        return (li.source, "url", li.source_url.strip())
    return (li.source, "key", li.dedupe_key())


def _same_place(a: Listing, b: Listing) -> bool:
    """False when two rows that share a street line are provably in different places: both
    give a zip and the zips differ, or both give a county and the counties differ. A side
    that gives neither cannot contradict the other. 2026-12-23: "Indian Mound Rd" (no house
    number) is two listings, one in Greenwood 29662 and one in Laurens 29692."""
    za, zb = (a.zip_code or "").strip()[:5], (b.zip_code or "").strip()[:5]
    if za and zb and za != zb:
        return False
    ca, cb = (a.county or "").strip().lower(), (b.county or "").strip().lower()
    if ca and cb and ca != cb:
        return False
    return True


def _url_names_one_record(url: str) -> bool:
    """False for a site's front page (no path, no query): a link every record of a source
    shares is not an identity. 2026-12-23: the SC court index gives every case the link
    https://publicindex.sccourts.org/, so all 1,965 court rows (four counties) matched ONE
    fresh Charleston case and were given its case number."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return False
    return bool(u.path.strip("/") or u.query)


def _index_fresh(fresh: list[Listing]) -> dict:
    """Fresh rows by identity. An identity that two DIFFERENT fresh records share (their
    own keys differ) names neither, so each of those rows falls back to its own key: no
    prior row can then be matched to, and patched from, the wrong record."""
    groups: dict = {}
    for li in fresh:
        groups.setdefault(_sid(li), []).append(li)
    out: dict = {}
    for sid, rows in groups.items():
        if len({r.dedupe_key() for r in rows}) <= 1:
            out[sid] = rows[-1]
        else:
            for r in rows:
                out[(r.source, "key", r.dedupe_key())] = r
    return out


def _mark_landed(li: Listing) -> None:
    """Mark a row this script adds so scripts/enrich_landed.py picks it up. Court-index rows are
    left unmarked: whether that source stays is not decided."""
    if li.source not in (SC_PI_SLUG, SC_PI_JUDGMENT_SLUG):
        li.raw.setdefault("landed_by", "scripts/daily_api_refresh.py")


def _direct_match(li: Listing, fresh_by_id: dict) -> tuple:
    """(identity, fresh record or None) by the row's own address, link or key."""
    sid = _sid(li)
    fr = fresh_by_id.get(sid)
    if fr is not None and sid[1] in ("addr", "url") and not _same_place(li, fr):
        fr = None  # same street text or link in another zip or county: a different property
    if fr is None and sid[1] != "key":
        # the fresh side fell back to its own key (a shared identity): match on that
        sid = (li.source, "key", li.dedupe_key())
        fr = fresh_by_id.get(sid)
    return sid, fr


def _zip_or_county_agrees(a: Listing, b: Listing) -> bool:
    """_same_place, and at least one of zip or county is given by both."""
    za, zb = (a.zip_code or "").strip()[:5], (b.zip_code or "").strip()[:5]
    ca, cb = (a.county or "").strip(), (b.county or "").strip()
    return _same_place(a, b) and bool((za and zb) or (ca and cb))


def _facts_conflict(rows: list[Listing]) -> bool:
    """True when two of these records name different parcels, cases, cities or owners."""
    for field in ("parcel_id", "case_number", "city", "owner_name"):
        seen = {re.sub(r"[^A-Z0-9]", "", str(getattr(r, field, "") or "").upper()) for r in rows}
        if len(seen - {""}) > 1:
            return True
    return False


def _own_page(url: str) -> bool:
    """A Realtor.com property page: its link belongs to one property."""
    return "realtor.com/realestateandhomes-detail/" in (url or "")


def _house_numbers_differ(a: Listing, b: Listing) -> bool:
    """Both name a house number (99999 is a placeholder) and they are not the same."""
    seen = set()
    for r in (a, b):
        m = re.match(r"\s*(\d+)\b", r.street_address or "")
        if m and set(m.group(1)) != {"9"}:
            seen.add(m.group(1))
    return len(seen) > 1


def _link_matches(prior: list[Listing], fresh_by_id: dict) -> dict:
    """{id(prior row): fresh identity} for rows that can only be found by their link.

    A board row can lose a placeholder address ("99999 Tipton Ln") that the next pull still
    carries, and then matches nothing by address: the same listing was added again every day.
    The link is used only for a row with no street, or whose link is its property's own page
    (there the house numbers must not differ: a row can also carry a street the next pull
    lacks), against one fresh record that no row matched by address, in the same zip or county. Where the record and the rows claiming it are in
    different places or name different parcels, cases, cities or owners, none of them gets it
    (some sources give several listings one index-page link)."""
    by_url: dict = {}
    for fsid, fr in fresh_by_id.items():
        url = (fr.source_url or "").strip()
        if url and _url_names_one_record(url):
            by_url[(fr.source, url)] = None if (fr.source, url) in by_url else fsid
    taken: set = set()
    for li in prior:
        sid, fr = _direct_match(li, fresh_by_id)
        if fr is not None:
            taken.add(sid)
    claims: dict = {}
    for li in prior:
        own = _own_page(li.source_url)
        if ((li.street_address or "").strip() and not own) or _direct_match(li, fresh_by_id)[1] is not None:
            continue
        fsid = by_url.get((li.source, (li.source_url or "").strip()))
        if (fsid is not None and fsid not in taken and _zip_or_county_agrees(li, fresh_by_id[fsid])
                and not (own and _house_numbers_differ(li, fresh_by_id[fsid]))):
            claims.setdefault(fsid, []).append(li)
    out: dict = {}
    for fsid, rows in claims.items():
        sides = rows + [fresh_by_id[fsid]]
        if (_facts_conflict(sides) or not all(_same_place(a, b) for a in sides for b in sides)
                or any(_house_numbers_differ(a, b) for a in sides for b in sides)):
            continue
        out.update({id(r): fsid for r in rows})
    return out


def _build_patches(prior: list[Listing], fresh_by_id: dict, *, apply_status: bool,
                   today: str, healthy: set[str] | None = None,
                   ) -> tuple[dict[str, dict], list[Listing], dict[str, int], int]:
    """(patches keyed by dedupe_key, genuinely-new fresh rows, would_delist counts by
    source, newly_tracked count). See this module's own docstring, point 3, for why the
    day-threshold is measured from refresh_tracking_started, never from the old
    (possibly months-stale) last_seen.

    `healthy`: sources whose pull was healthy THIS run (>= HEALTHY_MIN fresh rows). A
    prior row whose source is NOT in `healthy` (a thin pull, or a hard block like
    foreclosure.com's 403) is skipped entirely -- no miss counted, no freshness field
    touched -- because a thin/blocked pull means "we don't know," not "confirmed absent";
    miss-counting it would start building toward no_longer_listed on a row this run
    never actually got to look at. None means every source in `prior` is treated as
    healthy (the unit-test default, where callers already hand-pick which rows to pass)."""
    matched: set = set()
    patches: dict[str, dict] = {}
    would_delist: dict[str, int] = {}
    newly_tracked = 0
    by_link = _link_matches(prior, fresh_by_id)
    for li in prior:
        if healthy is not None and li.source not in healthy:
            continue
        raw = li.raw if isinstance(li.raw, dict) else {}
        key = li.dedupe_key()
        sid, fr = _direct_match(li, fresh_by_id)
        if fr is None and id(li) in by_link:
            sid = by_link[id(li)]
            fr = fresh_by_id[sid]
        patch: dict = {}
        if fr is not None:
            matched.add(sid)
            scal = fr.model_dump(mode="json", include={"source_url", "case_number",
                                                        "opening_bid", "last_seen"})
            if fr.source_url:
                patch["source_url"] = scal["source_url"]
            if fr.case_number:
                patch["case_number"] = scal["case_number"]
            if fr.opening_bid:
                patch["opening_bid"] = scal["opening_bid"]
            patch["last_seen"] = scal["last_seen"]
            raw_patch = {"last_refresh_seen": today, "refresh_misses": 0}
            if raw.get("refresh_tracking_started") is None:
                raw_patch["refresh_tracking_started"] = today
                newly_tracked += 1
            if raw.get("listing_status") == "no_longer_listed":
                raw_patch["listing_status"] = None  # relisted -- clear the flag
                raw_patch["delisted_since"] = None
            patch["raw"] = raw_patch
        elif (li.source or "").startswith(SEARCH_WINDOW_SOURCES):
            # A court search returns one county's recent window, never the whole docket:
            # a case missing from it is "not looked at", not "gone". No miss is counted.
            continue
        else:
            tracking_started = raw.get("refresh_tracking_started")
            raw_patch = {"refresh_misses": int(raw.get("refresh_misses", 0) or 0) + 1}
            if tracking_started is None:
                raw_patch["refresh_tracking_started"] = today
                newly_tracked += 1
                days_absent = 0
            else:
                last_confirmed = raw.get("last_refresh_seen") or tracking_started
                try:
                    days_absent = (date.today() - date.fromisoformat(last_confirmed)).days
                except ValueError:
                    days_absent = 0
            threshold = _delist_days_for(li.source or "")
            if (tracking_started is not None and days_absent >= threshold
                    and raw.get("listing_status") != "no_longer_listed"):
                would_delist[li.source or "?"] = would_delist.get(li.source or "?", 0) + 1
                if apply_status:
                    raw_patch["listing_status"] = "no_longer_listed"
                    raw_patch["delisted_since"] = today
            patch["raw"] = raw_patch
        if key:
            patches[key] = patch
    new_rows = [fr for sid, fr in fresh_by_id.items() if sid not in matched]
    return patches, new_rows, would_delist, newly_tracked


async def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                     help="scrape + compute, print counts, write nothing")
    args = ap.parse_args()
    dry_run = args.dry_run or os.environ.get("REFRESH_DRY_RUN", "").strip().lower() in ("1", "true", "yes")
    apply_status = os.environ.get("REFRESH_APPLY_STATUS", "").strip().lower() in ("1", "true", "yes")
    # 2026-12-22: the freshness patches (last_seen/refresh_misses bookkeeping on rows
    # the board already has) and the append of genuinely-new rows are two different
    # risk levels -- a new row needs a source/lead-type breakdown and a hand-read before
    # it should land (see docs note "daily API refresh: 3,568 new rows held for review"),
    # while the patches are pure freshness bookkeeping on rows already vetted once. This
    # lets a run apply the patches today without also appending the new rows.
    skip_new_rows = os.environ.get("REFRESH_SKIP_NEW_ROWS", "").strip().lower() in ("1", "true", "yes")

    docs = REPO / "docs"
    today = date.today().isoformat()

    # ---- same-process overlap guard (mirrors lrcpwa_refresh.py's RUN_LOCK, 2026-12-22):
    # a SEPARATE, narrower guard than the board lock below -- this just stops two copies of
    # THIS script racing each other; it is not held during the fetch phase's network calls,
    # only around main() as a whole so an accidental double-invocation (a manual run landing
    # on top of the scheduled one) can't double-count misses/tracking-started dates.
    run_lock = REPO / "logs" / ".daily_api_refresh.lock"
    run_lock.parent.mkdir(parents=True, exist_ok=True)
    fh = open(run_lock, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("RESULT: skipped — another daily_api_refresh run holds "
              "logs/.daily_api_refresh.lock", flush=True)
        return 0
    try:
        fh.seek(0); fh.truncate(); fh.write(f"{os.getpid()}\n"); fh.flush()
        return await _run(docs, today, dry_run=dry_run, apply_status=apply_status,
                          skip_new_rows=skip_new_rows)
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


async def _run(docs: Path, today: str, *, dry_run: bool, apply_status: bool,
               skip_new_rows: bool = False) -> int:
    t0 = time.time()

    # ---- STREAM phase: the daily-managed subset only, never the whole board. NO LOCK --
    # a read-only stream (board_db route: an ordinary SELECT; file route: a read of files
    # no writer is mutating in place) needs none.
    prior = _stream_prior(docs, TRACKED_SOURCES)
    print(f"[{time.strftime('%H:%M:%S')}] streamed {len(prior)} daily-managed prior rows "
          f"({time.time() - t0:.1f}s)", flush=True)

    # ---- FETCH phase: every external call lives here. NO LOCK -- this is the whole point
    # of the 2026-12-22 restructuring (see module docstring, point 1).
    fresh, by_src, errors = await _fetch_browserless(DEFAULT_SLUGS)
    sc_fresh, sc_err = await _fetch_sc_public_index_charleston()
    if sc_err:
        errors[SC_PI_SLUG] = sc_err
        print(f"  ! {SC_PI_SLUG} (charleston) failed: {sc_err}", flush=True)
    else:
        for li in sc_fresh:
            by_src[li.source] = by_src.get(li.source, 0) + 1
        fresh.extend(sc_fresh)

    attempted = len(DEFAULT_SLUGS) + 1  # +1 for the Charleston lane
    print(f"[{time.strftime('%H:%M:%S')}] fresh: {len(fresh)} listings — {by_src} "
          f"(errors: {errors or 'none'})", flush=True)

    if attempted >= ERROR_RATE_MIN_ATTEMPTS and len(errors) / attempted >= ERROR_RATE_STOP:
        print(f"RESULT: aborted — {len(errors)}/{attempted} sources hard-errored "
              f"(>= {ERROR_RATE_STOP:.0%}), refusing to touch the board. "
              f"reason=high_error_rate errors={errors}", flush=True)
        return 5

    if not fresh:
        print("RESULT: aborted — no fresh listings scraped from any source. "
              "reason=no_fresh_listings", flush=True)
        return 1

    # Per-source healthy/carryover guard (unchanged from the pre-2026-12-22 script): a thin
    # pull (<HEALTHY_MIN) is treated as a transient failure -- its prior rows are only
    # bookkept (miss-counted), never wiped, by simply excluding its fresh rows from matching.
    healthy = {s for s in (DEFAULT_SLUGS | {SC_PI_SLUG, SC_PI_JUDGMENT_SLUG})
              if by_src.get(s, 0) >= HEALTHY_MIN}
    thin = {s for s in by_src if by_src.get(s, 0) and s not in healthy}
    if thin:
        print(f"[{time.strftime('%H:%M:%S')}] thin pull (<{HEALTHY_MIN}, prior kept as-is): "
              + ", ".join(f"{s}={by_src.get(s, 0)}" for s in sorted(thin)), flush=True)
    fresh = [li for li in fresh if li.source in healthy]

    fresh_by_id = _index_fresh(fresh)
    patches, new_rows, would_delist, newly_tracked = _build_patches(
        prior, fresh_by_id, apply_status=apply_status, today=today, healthy=healthy)

    for li in new_rows:
        _regrade(li)
        if not isinstance(li.raw, dict):
            li.raw = {}
        _mark_landed(li)
        li.raw["last_refresh_seen"] = today
        li.raw["refresh_tracking_started"] = today
        li.raw["refresh_misses"] = 0

    if mark_new_listings and new_rows:
        try:
            mark_new_listings(new_rows)
        except Exception:
            pass
    dedupe(new_rows)  # in-place same-batch de-dup of the genuinely-new rows only

    def _summary(mode: str, extra: str = "") -> str:
        found_word = "found" if skip_new_rows else "added"
        return (f"RESULT: {mode} patched={len(patches)} {found_word}={len(new_rows)} "
                f"would_delist={would_delist} newly_tracked={newly_tracked} "
                f"apply_status={apply_status} skip_new_rows={skip_new_rows}{extra}")

    if dry_run:
        print(_summary("dry_run") + " — board not written", flush=True)
        return 0

    try:
        # 45 min: a full board export holds this lock ~20 min, and giving up early
        # throws away the whole day's fetch.
        with board_lock(REPO, owner="daily_api_refresh.py", wait=2700.0):
            pstats = patch_existing_rows(
                patches, {"notes": "daily API freshness refresh"}, docs_dir=docs
            ) if patches else {"applied": 0}
            if skip_new_rows:
                astats = {"applied": 0, "skipped": len(new_rows)}
            else:
                astats = append_new_rows(
                    new_rows, {"notes": "daily API freshness refresh: new listings"},
                    docs_dir=docs
                ) if new_rows else {"applied": 0}
        print(_summary("ok", f" (patch_applied={pstats.get('applied', 0)} "
                             f"append_applied={astats.get('applied', 0)} "
                             f"append_skipped={astats.get('skipped', 0)})"),
              flush=True)
        return 0
    except BoardLockBusy as exc:
        print(f"RESULT: deferred — {exc} — {len(patches)} patch(es)/{len(new_rows)} new "
              f"row(s) not applied this run (freshness bookkeeping recomputes fresh from "
              f"the scrape next run; nothing lost to a crash)", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
