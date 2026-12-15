# Watauga rollback_exposure build: repo pattern checklist

Sources read (paths under src/foreclosure_scraper/ and scripts/):
- enrichment_currituck_rollback_exposure.py + scripts/backfill_currituck_rollback_exposure.py (bulk roll, local join)
- enrichment_brunswick_rollback_exposure.py + scripts/backfill_brunswick_rollback_exposure.py (live per-row search)
- enrichment_dare_tax_search.py + scripts/backfill_dare_tax_search.py (idempotency model to copy)

## Module (enrichment_*.py) shape
- `from __future__ import annotations`, structlog `log`, `from .models import Listing`.
- Module constants: COUNTY/STATE, `ENABLED = os.environ.get("FORECLOSURE_<X>_ROLLBACK") != "0"` (Currituck, Brunswick) kill-switch. Disabled returns `{"skipped": ...}`.
- Public entry `enrich_<x>(listings) -> stats dict`. Currituck's is `async` and takes no session; Dare's is sync, takes `session=None, max_rows=None`, and defers the network import (`from curl_cffi import requests as creq`) into the function.
- Helpers: `_is_<county>_nc(li)`/`_eligible(li)`, `_already_done(raw)`, a pure `build_*_block(...)` (returns None, never a fabricated zero), pure parsers.
- Write only to `li.raw[...]`; first coerce `if not isinstance(li.raw, dict): li.raw = {}`.
- One bad row must not kill the run: `except Exception:  # noqa: BLE001`, `log.error(..., traceback=traceback.format_exc())`, `stats["fetch_errors"] += 1`, `continue`.

## Currituck (bulk, no per-row live queries): enrich_currituck_rollback_exposure()
- Builds `targets` (county/state + usable PIN + not done), returns stats early if empty.
- Fetches the full roll ONCE inside `httpx.AsyncClient(timeout=_FETCH_TIMEOUT, headers={"User-Agent": _UA})` via `fetch_deferrals(c)`; `parse_deferrals(xlsx_bytes) -> dict[pin10, rec]` is a pure zip/XML parse (no openpyxl). A failed fetch is caught, `errors += 1`, returns stats (no crash).
- Local join by normalized key: `_board_pin10(li.parcel_id)` against `by_pin`. No hit means `continue` (nothing written).
- WARNING: Currituck's `_already_done` is also positive-only (`rollback_exposure.deferred_value is not None`). Harmless for a one-shot bulk join (no network per row), but do NOT copy it for Watauga if any per-row fetch is involved.

## Brunswick (live per-row): do NOT copy its idempotency
- `_already_done(raw)` = `isinstance(raw.get(RAW_KEY), dict)`. RAW_KEY is only set on a POSITIVE match, so every non-matching row is `_eligible` again and re-queried every run. This is the known bug.
- Other usable bits: owner filter (`is_entity`, `match_owner`), `MAX_DISTINCT_PARCELS` cap, `_best_parcel_match()` with `address_relation`, `ENABLED` env switch.

## Dare idempotency: the model to copy (enrichment_dare_tax_search.py)
- `SRC_KEY = "dare_delinquent_tax"` (line ~83). Separate from the outcome keys `RAW_KEY` (`multi_year_delinquent_tax`, only on a qualifying result) and `TWO_YEAR_KEY` (`two_year_delinquent`, always written).
- `_already_done(raw)` (line ~157): `isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)`. It tests the ATTEMPT marker, not the outcome.
- `_eligible(li)` (line ~161) ends with `and not _already_done(raw)`.
- In `enrich_dare_tax_search()` after a SUCCESSFUL fetch (even bills == [] i.e. "no record" sentinel, or all paid) it always sets
  `li.raw[SRC_KEY] = {"bills": bills, "fetched_at": <utc iso>, (+ "tax_parcel" if crosswalked)}`.
  Only then does it conditionally add `RAW_KEY` (if `build_block()` is truthy) and unconditionally `TWO_YEAR_KEY`. So match or no match, the row is marked and never re-fetched.
- Honest limits to mirror consciously: a fetch EXCEPTION or an unresolved crosswalk `continue`s BEFORE the marker is written, so transient errors and crosswalk misses are retried next run (crosswalk_misses are therefore re-queried; a Watauga design should write an attempt marker with e.g. `{"status": "no_match", "fetched_at": ...}` for definitive no-match, and leave it unmarked only for transient errors).
- Watauga requirement: SRC_KEY-style dict written for EVERY definitively attempted row (match, no match, empty result); `_already_done` checks the key, not the positive block; `fetched_at` UTC iso string; stats counters for eligible/fetched/qualified/fetch_errors.

## Backfill script (scripts/backfill_<x>.py) CLI + board I/O
- Header: `REPO = Path(__file__).resolve().parent.parent; sys.path.insert(0, str(REPO/"src"))`; imports with `# noqa: E402`.
- Args (argparse): `--dry-run`, `--allow-large` (store_true), `--max-rows` (int, default 50; Dare). Brunswick lacks `--allow-large` and reads only the env var; use the Dare/Currituck form.
- Row selection: stream with `board_stream.iter_board_rows(docs / "listings.json.gz")` (NEVER `load_board()`/`write_artifact()` here); build light listings `Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS + ("raw","state","county","parcel_id")})`; filter with the module's `_eligible`; key by `li.dedupe_key()`; snapshot `before[key] = dict(li.raw)`; stop at `max_rows`.
- Writeback: run the enricher on the light listings, diff `li.raw` vs `before` for the watched keys (`_WATCH_KEYS = (SRC_KEY, RAW_KEY, TWO_YEAR_KEY)`), build `patches[key] = {"raw": raw_patch}`, then ONE `patch_existing_rows(patches, {"qualified": n}, docs_dir=docs)`; print `applied/existing/not_found/duplicate_key_matches`.
- Dry-run: enrichment still hits the live source (no network-free mode); `--dry-run` only skips the write (Dare prints "DRY RUN -- nothing written." and returns 0 before size check/lock). Currituck uses `contextlib.nullcontext()` instead of the lock when dry-run.
- --allow-large: `size_state = board_patch_size_state(docs)`; `_allow_large = args.allow_large or env BOARD_PATCH_ALLOW_LARGE in (1,true,yes)`; if `not size_state["ok"] and not _allow_large`: print "REFUSING: <reason>. Re-run with --allow-large." and return 1; if allowed set `os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"` before patching.
- Lock: `from foreclosure_scraper.web_artifact import BoardChangedSinceLoad, BoardLockBusy, board_lock`. Write inside `with board_lock(REPO, owner="<x>_backfill", wait=600, poll=10):` (REPO = real absolute path). Dare wraps it in an 8-attempt retry loop catching `(BoardLockBusy, BoardChangedSinceLoad)` (lock taken between slow live fetches and the write). Brunswick uses `wait=1800`.
- Lock is taken ONLY around the write, after the live fetches, so fetching does not hold the lock.
- Shell form: `scripts/with_board_lock.sh <owner> [--wait S] [--max-runtime S] -- <command>`; exports FORECLOSURE_BOARD_LOCK_HELD so the script's own `board_lock()` proceeds inside it. Exit 75 = lock held, 76 = memory gate. Not needed when the script calls `board_lock()` itself (these backfills do), but valid wrapper.
- Polite pacing: Dare wraps the session in `_PacedSession` (1.0s sleep before each `.get`).
- Other: exits `0` with "nothing to do." when no candidates/patches.

## Tests
- Layout: tests/test_enrichment_dare_tax_search.py, tests/test_currituck_rollback_exposure.py. No Brunswick rollback test exists (gap). Watauga existing: tests/test_enrichment_watauga_tax_search.py, test_verification_tax_lien_watauga.py.
- Dare: fixtures in tests/fixtures/ (dare_taxcert_allpaid.html, _norecord.html, _onedelinquent.html; also watauga_tax_search_multiyear.html / _noresults.html). `FIXTURES = Path(__file__).parent / "fixtures"`; test pure parsers on fixtures, URL builders, `_eligible` shapes, and enrich with a fake session object (`.get()` returning object with `.text`); also failure cases (crosswalk network failure counted as fetch_error, no crash).
- Currituck: no fixture files; builds a minimal real OOXML xlsx in-test (`_build_xlsx`, sharedStrings), `_li()` Listing factory, `@pytest.mark.asyncio`-style async tests with `monkeypatch` of the fetch function. Cases: matched gets block, no hit gets no fabricated record, existing record not re-targeted, failed fetch never crashes, `_already_done` semantics.
- Required Watauga tests (add): idempotency: second run over a no-match row does NOT re-fetch (assert fake session call count unchanged); marker written for no-match; transient error leaves row unmarked; `_already_done` true for marker with no positive block.
- Run: `.venv/bin/python -m pytest -q tests/test_<x>.py`.

## Checklist for the builder
1. Module enrichment_watauga_rollback_exposure.py: ENABLED env switch, `_eligible`, Dare-style `SRC_KEY` + `_already_done` on the marker, pure parse + `build_*_block` returning None when no real value, try/except per row, stats dict, UTC `fetched_at`.
2. Marker written for EVERY definitive attempt (match / no match / empty); not for exceptions.
3. Prefer bulk fetch + local join if Watauga offers a full roll (Currituck); otherwise per-row with a paced session (Dare).
4. Backfill script: `--dry-run`, `--allow-large`, `--max-rows`; iter_board_rows; one patch_existing_rows under board_lock(owner=..., wait=600) with the 8-attempt retry; size_state gate; dry-run skips write only.
5. Never load_board()/write_artifact in the backfill.
6. Tests with fixtures in tests/fixtures/ and idempotency tests above.

Note: untracked scripts/backfill_watauga_rollback_exposure.py and src/.../enrichment_watauga_rollback_exposure.py already exist in the working tree (not reviewed here).
