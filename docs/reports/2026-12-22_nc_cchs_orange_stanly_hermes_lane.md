# Orange + Stanly NC deed-office runs, Hermes lane (t_62a4ea0f), IN PROGRESS

Script: `scripts/hermes_nc_cchs_lane_loop.py --county Orange|Stanly [--loop|--status|--dry-run|--clear-checkpoint]`.
Separate from the default nc_polite session (rod/nc_cchs_classic.py untouched; the adapter swap is in-process only).
Mac, $0, no CAPTCHA. 3.6 s between requests; a block (403/429/challenge/Turnstile) benches the county 24 h in
`var/hermes_nc_cchs_lane_state.json`; 8 errors in a row pause 30 min (up to 8 pauses), not a 24 h bench.
Stamps via the real `enrich_generic_rod` (screened_none_found only for status ok and not truncated; the module has no
`search_by_name_status`, so the script adds one in-process, otherwise clean negatives were never stamped). Patches via
`patch_existing_rows` under `board_lock`, raw['rod'] only. Logs `logs/hermes_nc_cchs_<County>.log`, stop file
`logs/hermes_nc_cchs_<County>.stop`, pidfile beside it. Hits sample: `var/hermes_nc_cchs_<County>_hits.json`.

## State at 2026-12-22 01:55 EST
- Eligible at start: Orange 3,487, Stanly 1,826 (owner or defendant present, no raw['rod']).
- Stanly (us4 moved host, browser search_token via patchright, POST in page): ~357 real lookups, ~170 hits written to the board
  (patch_existing_rows matched=applied each chunk). Hand-check at 300+: 10 random Stanly hits read back from the board; every
  instrument's party names match the board owner (e.g. Corner Lot Properties LLC, Woodward Robert Lloyd, Listopad Michael).
  Checkpoint cleared, loop running detached.
- Orange (curl_cffi chrome impersonation): 153 real lookups, written. Then Cloudflare began answering 525 (origin SSL handshake
  failure, not a block) on every URL; the loop pauses 30 min and retries. Orange has NOT reached the 300 hand-check yet.
- Bugs fixed on the way: playwright sync calls must stay on one thread (single-worker pool); unparsable names are skipped;
  a transient error no longer benches a county for 24 h.

## Remaining
Orange 3,300+ rows (waits on origin recovery, then stops at 300 for the hand-check, `--clear-checkpoint`), Stanly ~1,450 rows.
No crontab change, no push. Surry untouched (main loop).

## Update 2026-12-22 03:55 EST (t_e094abcb): Stanly empty chunks, Orange 525

**Stanly.** From 03:05 to 03:42 the loop ran 8 chunks of searched=60, with_instruments=0, screened_none_found=0 and logged "chunk result ok". `real_total` stayed at 530 the whole time, so no lookup returned status ok. The last good chunk was 03:00 (11 instruments, 39 screened). No `patch_existing_rows` line appears after 03:00:55, so no row was stamped screened during the empty chunks. The in-process browser token or session had gone stale and was not re-minted, because the reply was not the `session_expired` text the code watches for.

Fix in `scripts/hermes_nc_cchs_lane_loop.py`:
- A chunk with searched>0, no ok lookup, no instruments and no screened answers now returns "empty" and logs the most common non-ok reasons. It is never patched or counted as ok.
- On "empty" the loop resets the session (closes the browser and re-mints the token) and retries, up to 2 times.
- If it is still empty, it pauses 30 min and tries once more.
- If that also fails, it stops the county for 1 h (`blocked_until` in `var/hermes_nc_cchs_lane_state.json`) and exits.

Verification: killed the old pid 87286 and removed the fleet-placed `logs/hermes_nc_cchs_Stanly.stop`. A fresh process (pid 18783) minted a token and its first chunk came back with real_total=60, 12 instruments, 46 screened, 57 patches written and read as applied. The empty-chunk retry and stop path has not been triggered live, only the syntax-checked code path.

**Orange.** Stopped pid 83756. At 03:43 EST both `rod.orangecountync.gov/orangenc/` and `/OrangeNCNW/application.asp` still return HTTP 525 (the origin's TLS handshake fails behind Cloudflare). Not restarted. Retry after 10:00 EST at half pace: set `PACE_S = 7.2`, run `--status` first, and confirm a 200 on the root before `--loop`.

## Update 2026-12-22 09:55 EST (t_eff22c5e): Orange still 525, Stanly's 16 unstamped rows explained

**Orange.** One request each (plain curl and curl_cffi chrome) to `rod.orangecountync.gov/` and `/orangenc/` at about 09:15 EST: HTTP 525 (Cloudflare cannot complete TLS to the origin). Still down, so the loop was left stopped and not relaunched. 153 of 3,487 rows done, 3,394 eligible. When it returns: set `PACE_S = 7.2`, `--status`, confirm a 200 on the root, then `--loop`; stops at 300 for the hand-check of 10 hits.

**Stanly, why the 16 never stamped.** They were not "nothing found" rows that failed to stamp for a stamping bug. All 16 are DEQ underground-storage-tank facility rows (14 share one `url:` dedupe key, 2 share `addr:browns hill rd|NC:stanly`). `patch_existing_rows` refuses a weak `url:`/`addr:` key that matches more than one board row (`unsafe_identity_skipped`), so the patch dict was emptied (patches 0, applied 0). That refusal is correct: stamping by that key would write one facility's deed answer onto unrelated rows. The loop ignored the refusal, never added the keys to its skip set, and so re-asked them every chunk. (They are also environmental sites, not owner-distress leads.)

Fix in `scripts/hermes_nc_cchs_lane_loop.py`: keys refused by the patch are saved per county as `unstampable` in `var/hermes_nc_cchs_lane_state.json` and excluded from `eligible()`; a batch with patches where `applied` is 0 now returns "idle" and the loop exits. Test: `tests/test_hermes_nc_cchs_lane_refused.py` (2 pass). Live run at 09:42 (24 eligible: the 16 plus 8 newer rows): 24 lookups, 17 clean negatives, 1 patch applied and read back (`applied=1`), the 16 recorded as unstampable, loop exited with "done". The 16 are not stamped on the board and cannot be without a per-row key; they stay unstamped on purpose. 7 other rows (a vick rd addr plus 6 case: keys) got no clean-negative answer and remain eligible for a later pass; I did not chase them. Spend $0, no crontab change, no push. Stop file removed (loop not running).
