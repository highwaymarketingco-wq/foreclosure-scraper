# Cleveland NC CCHS lien sweep with browser-minted search_token (t_d3811463)

Script: `scripts/cleveland_cchs_lien_loop.py` (detached-loop mode: `--loop`; pidfile `logs/cleveland_cchs_loop.pid`,
log `logs/cleveland_cchs_loop.log`, stop file `logs/cleveland_cchs_loop.stop`, expiry 2026-12-28). Mac, patchright, one tab.
Cost: 0 dollars (no paid services).

Method: token read from the application.asp body (patchright), every SearchService.asp call sent as POST with
`search_token` from inside the page, 2.5s pacing, re-mint on `session_expired`. It reuses `CS.sweep` and `CS.stamp_for`, so
the stamp is the same `raw['rod_lien_sweep']` as the 13-county backfill (`backfill_cchs_lien_sweep.py`).

Result (real, from the log and a board read-back):
- Eligible: 380 Cleveland NC rows with an owner and no stamp.
- Sweep: walled=None, error=None, window 2016-01-01..2026-12-21, index 896 instruments (888 from the existing cache plus 8 newly read
  in the recent re-read window, which used the token path: 1 window).
- Staged 326 patches (found 5, possible 2, none_found 329 by row count; 44 unmatchable owner names, not stamped, listed in `data/cleveland_cchs_unmatchable.txt`).
- Applied: `patch_existing_rows` matched 324, applied 325 (1 duplicate-key match), not_found 0, written true. 2 rows skipped as unsafe identity (deq.nc.gov URLs).
- Board read-back (Cleveland NC): none_found 1,494, found 41, possible 18 carry a stamp. 56 rows with an owner remain unstamped (44 unmatchable, the rest skipped/duplicate).
- Board lock taken only inside the apply (one batch). Board db rows 1,009,099, write_seq 527.

Caveats: the bulk of the 2016-2026 index came from an earlier cached sweep, not this run; this run re-read only the recent window
through the token path (7 windows of history were not re-fetched). Only 1 window was needed because the cache already claimed 2016 onward.
The loop exited on completion (done), so nothing is running. No crontab change, no push.
