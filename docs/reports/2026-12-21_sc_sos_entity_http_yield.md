# SC SOS entity lookup: HTTP path yield check (2026-12-21)

Read-only. No board writes, no crontab change, no push. Board was only streamed (`iter_board_rows`, 40 s, 316 MB peak).

## 1. The premise is wrong: the cron is not running `--http`

`crontab -l` entry (every 4 h, `0 */4 * * *`):

    BOARD_PATCH_ALLOW_LARGE=1 SC_SOS_ENTITY_MAX=10 .venv/bin/python3 scripts/run_sc_sos_entity.py >> logs/run_sc_sos_entity_cron.log

There is no `--http` flag. Every logged run is the old patchright + Groq-Whisper audio-CAPTCHA path. The HTTP path (`sc_sos_entity_http.py`, commit 4b35ba46c) has never run on a schedule, so there are no HTTP cron logs to measure. I measured the cron's audio path from its log and measured the HTTP path with two live probes (below).

## 2. What the scheduled (audio) path actually delivers

Source: `logs/run_sc_sos_entity_cron.log`, 12 runs, 2026-12-19 16:02 to 2026-12-21 12:11, 10 names each = 120 lookups.

| metric | value |
|---|---|
| lookups logged as "checked" | 120 |
| CAPTCHA unsolved (lookup logged as `not_found` anyway) | 26 (22%) |
| lookups with a real answer | 94 (78%) |
| entities found | 28 (23% of lookups) |
| individual audio solves OK / verify-failed | 94 / 58 (62% per attempt) |
| `no_audio_url` events (Google blocked the audio challenge) | 208 |
| run duration | 7 to 78 min, typically 15 to 30 |
| cost | Groq Whisper, no per-lookup billing in the logs |
| rows actually written | 17 patches applied (runs 3 to 9); runs 1 and 2 hit BoardLoadTooLarge and cached 8 and 5 patches |
| last 3 runs (12-21 04:00, 08:00, 12:00) | 0 found, 0 written, 30 lookups wasted |

Two real defects, both silent:

1. **The queue is stuck.** A `not_found` result is not written to the board, so the same names are retried every run. The log has 92 `not_found` lines but only 21 distinct names. `1930 MARION STREET OWNER LLC` was retried 12 times (every run), `FLIPPING BLONDES LLC` 10 times. The first 10 distinct names in board order are exhausted, so each new run re-checks the same dead ones. The cron is effectively at zero yield.
2. **"checked=10 unsolved_captcha=0" is false.** The summary counter says 0 unsolved while the per-name log shows `captcha_unsolved` in 8 of 12 runs (26 total). Those lookups are reported as `not_found`. Names the audio path called not found, HTTP found as `Good Standing` (`MCM EQUITIES LLC`, `W E S PROPERTY GROUP LLC`). So audio-path "not found" is not evidence of absence.

Board counts now: 25 SC entity rows carry `raw.sc_sos_entity` (streamed count).

## 3. HTTP path: live probes (this session)

Both probes called `SCSOSHttp.lookup()` directly: no board load, no write. Names were taken from the cron log (mix of known-found, known-not-found, and audio-path failures).

| probe | names | 2Captcha solves | answered | errors / rejected tokens | time |
|---|---|---|---|---|---|
| 1 | 12 | 1 (60 s) | 12/12 | 0 | 137 s |
| 2 | 21 | 1 (72 s) | 21/21 | 0 | 192 s |

- 33/33 lookups returned a verified result table (the module raises rather than returning "not found" when the table is missing), 100% vs 78% for audio.
- 1 token served at least 21 lookups. Lookup time after the solve is about 4 to 6 s (including the 1.5 s pause).
- Mixed outcomes, so not a "returns the same thing" artifact: Good Standing, `WRX INC` Forfeited (a distress status), and verified no-match.
- Cost: 2 solves. The module docstring prices reCAPTCHA v2 at about $0.001 per solve ($0.003 in the CLI help). I did not read the 2Captcha balance, so these are list prices, not billed amounts: about $0.002 to $0.006 for both probes, roughly $0.0001 to $0.0003 per lookup at 21 lookups per token.
- Not tested: token reuse beyond 21 lookups; whether SC SOS rate-limits at hundreds of requests; what happens on a token expiry mid-run (the code re-solves once, up to `max_solves=5`).
- One more thing: `found=False` results are stored on the row (`raw.sc_sos_entity`), so a no-match name leaves the queue. That fixes defect 1 above.

## 4. How much work remains

Streamed board (987,081 rows, 556,262 SC):

- SC entity-owned rows with no lookup: **82,635** rows (the script's own dry run says 82,716; it does not drop names under 3 chars)
- Distinct normalized names behind them: **42,905**. One lookup patches every row sharing the name (largest names cover 679, 483, 375 rows; 8,997 names cover 2+ rows).
- 81 rows have names too short to search.

Full backlog at about 21 names per solve: about 2,050 solves, about $2 at list price. Time at about 5 s per name: about 60 hours of runtime, so the limit is wall clock, not money.

## 5. Recommendation

1. Owner action (I did not touch crontab): add `--http` to the cron line. Keep `BOARD_PATCH_ALLOW_LARGE=1`.
2. Batch size: raise `SC_SOS_ENTITY_MAX` from 10 to **40** now (one or two tokens, about 3.5 min per run). 40 names x 6 runs/day = 240 names/day, about 6 months for the backlog. Once a day or two of 40 shows 0 errors, go to **150** per run (about 13 min, 900 names/day, about 48 days). Do not go above about 200 per run until token reuse past 21 and SC SOS rate limits are tested; the 5-solve `max_solves` cap bounds worst-case cost to about $0.005 per run.
3. Each run still loads the board to write (`patch_existing_rows`). Do not run more often than every 4 h while the board is over the load ceiling; `BoardLoadTooLarge` caching already protects the results.
4. Fix the misleading counter in `sc_sos_entity.py` (audio path) if it is kept as a fallback: count `captcha_unsolved` and do not report it as `checked`/`not_found`.
5. Verified-no-match is worth writing: the HTTP path already does.

## 6. What did not work / caveats

- No HTTP cron history exists, so "real success rate from its logs" could only be measured for the audio path. HTTP numbers come from 33 manual lookups, small sample.
- I made no board writes, so no `board_manifest.py --verify` before/after was needed or run.
- 2Captcha dollar figures are list prices from code comments, not billing data.
- The probe scripts were in the scratch dir; nothing in the repo changed except this report.
