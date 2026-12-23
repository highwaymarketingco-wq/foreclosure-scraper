# dailyvision and parcelcache failures: diagnosis (2026-12-20)

Read-only investigation. No board writes, crontab edits or pushes.

## dailyvision (failed 12/16 to 12/20, `api_rc=1`)

**Cause: the API phase refuses to load the board because it is too big.**
Every failing run's log (`logs/daily-vision-*.log`) shows the same first lines:

    board.load_too_large ... 'board source is 8566 MB, over the 1200 MB ceiling'
    foreclosure_scraper.web_artifact.BoardLoadTooLarge  (daily_api_refresh.py:81 load_board)
    ==> !! api refresh FAILED rc=1 (continuing to vision on existing data)

The measured size grows each day: 7283 MB (12/16), 7464 (12/17), 7884 (12/18), 8226 (12/19), 8566 (12/20).
The ceiling is `BOARD_LOAD_MAX_SOURCE_MB = 1200` (`web_artifact.py:230`). The guard is working as designed.
The board has crossed it and daily_api_refresh.py has never been able to load it since.

- `run_daily_vision.sh` ignores the API failure and goes on to vision. The vision pass itself is healthy.
  The 12/20 log shows exit=0, 8 rows patched and pushed. The job event is still marked `failed` only because
  `api_rc=1` is folded into FAIL_NOTE.
  So the real damage is that the daily Fannie/REO link refresh (the "kills 404s" step) has not run for 5 days.
  Vision scoring is not affected.
- `daily_api_refresh.py` uses `load_board` (full materialisation). That is the wrong tool at ~986K rows.
- Why 3 "days running" in the ticket: 12/14 and 12/15 were skipped or locked and the failures start 12/16.
  Earlier 12/10 to 12/14 events were `skipped_lock`, so the failure is at least 5 runs old.
- Secondary noise, not the cause: nvidia backends return 403/410 (models retired 2026-11-24). They are
  auto-disabled each run but cost a few failed calls. Cloudflare occasionally sees truncated images (400).
  Gemini 503 and timeouts are routine.

**Not yet explained:** `_resolved_file_bytes` for the 79 gz parts reports 7314 MB, yet the part files on disk
look like roughly 0.5 GB in total. I did not resolve this. It needs a look at `_choose_board_source` (`res.paths`),
because if the check is over-counting, the ceiling fix would be different. Also `board.plain_disagrees_with_manifest`
was logged at 20:41 (plain listings.json size 7669690704 vs manifest 7669292822): a writer was mid-write at that moment
(pid 74576 backfill_sc_divorce, plus `listings.json.74576.tmp` 7.1 GB in docs/).

### Proposed fix (needs a human to apply)
1. Preferred: port `daily_api_refresh.py` from `load_board()` to the streaming or patch path that
   `patch_vision_gemini.py` already uses (`patch_existing_rows` / `read_board_records` in chunks), so it no longer
   needs the whole board in RAM. Per the HANDOFF rules, still run it under the board lock.
2. Stopgap: run it once with `BOARD_LOAD_ALLOW_LARGE=1`. Risky: the guard's own comment records OOM at this scale
   (RSS peak is already 3.3 GB for the vision step), so do this only with the memory gate and a supervised first run.
3. Make the wrapper report honestly: record `api_failed` separately from a vision failure, so a healthy vision pass
   is not logged as `failed`, and the dead API step is surfaced instead of buried.
4. Separately investigate why the board grew from about 598 MB to 7.6 GB plain for 986K rows. That growth is the root of
   the ceiling breach.

## parcelcache (failed 12/20 09:00Z, `rc=1`)

**Cause: `refresh_parcel_cache.py` returns 1 whenever any county fails, and 8 counties fail permanently.**
This is not a regression. The same failures occur in every weekly run (12/13 also `rc=1`, 38 to 36 refreshed per run).
12/20 run (`logs/parcel_cache_refresh.log`): 36 refreshed, 8 failed. The failing counties are:

| county | error | nature |
|---|---|---|
| Rutherford | 404 on count URL (earlier weeks: non-JSON body) | endpoint moved or dead, needs new URL |
| Williamsburg | refuses generic downloader | by design, needs `ingest_williamsburg_wthgis_parcels.py` |
| Horry | address overlay incomplete (302882/302882 downloaded) | Horry is EXCLUDED from scope, remove from the list |
| Charleston | count returned empty or non-JSON | endpoint blocking or changed |
| Greenwood | incomplete, 4000/39590 | server cap on page size, paging broken |
| Jasper | incomplete, 0/None | endpoint down or changed |
| Dorchester | count empty, ConnectTimeout gisportal.dorchestercounty.net | host unreachable |
| Georgetown | count empty, ConnectTimeout gis1.georgetowncountysc.org | host unreachable |

The safety design works: failed counties keep their previous cache and nothing is overwritten. The job also
takes no board lock and peaks at only about 640 MB RSS, so it is not hitting the board-size ceiling.
The only real effect is a weekly `failed` event that hides new problems, and 7 or 8 counties with stale parcel caches.

### Proposed fix
1. Drop Horry from the target list (excluded county, 2026-08-24). Skip Williamsburg in the generic loop and run its
   dedicated ingest instead.
2. Fix the cheap ones: Rutherford URL, Greenwood paging (the 4000-row stop looks like a `maxRecordCount` or offset bug),
   Jasper, and Charleston (check whether it is a blocking issue).
3. Dorchester and Georgetown are timeouts from this host. Retest from the VM, they may be geo or IP issues.
4. Change the exit logic: return 0 with a warning when failures are only counties on a known-bad list, and fail only on a
   new failure or on a county that was previously OK. Today the job reports `failed` forever, so a real regression
   would be invisible.

## Evidence
- `logs/job_events.jsonl` (dailyvision 12/16 to 12/20, parcelcache 12/13 and 12/20)
- `logs/daily-vision-20261216..20.log`, `logs/parcel_cache_refresh.log`
- `scripts/run_daily_vision.sh`, `scripts/parcel_cache_refresh.sh`, `scripts/refresh_parcel_cache.py:45-50`
- `src/foreclosure_scraper/web_artifact.py:230, 1434-1530`
