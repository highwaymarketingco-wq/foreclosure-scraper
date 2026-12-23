# SC SoS entity lookups at scale: 300-lookup run (2026-12-21)

No board write, no crontab change, no push. The run stopped at 138 lookups, not 300 (see section 3).

## What I checked first
- `2026-12-21_captcha_walled_inventory.md` (SC SoS row: 25,843 rows, "works over HTTP") and `2026-12-21_sc_sos_entity_http_yield.md` (cron never runs `--http`; audio path at 78%; 33/33 HTTP lookups; 82,635 rows / 42,905 distinct names unlooked).
- `docs/DONE_LEDGER.md`: SC SoS lines (t_6a322204 built the HTTP path, t_eece2add yield check). Not repeated: the audio path, the cron-log analysis and the 33-lookup probes.
- Note: the 25,843 in the inventory is the board's `sos_dissolution` count. The lookup queue is bigger: 82,635 rows with 42,905 distinct names.

## What I ran
`SCSOSHttp.lookup()` over a single session with 2Captcha solves (`max_solves=40`), names 100 to 400 in board order of rows with no `sc_sos_entity`. 1.5 s pause between lookups, same as production. Per-lookup log: `2026-12-21_sc_sos_entity_300_probe.jsonl`. 2Captcha balance was read before and after through the account API.

## Results (138 lookups attempted)
| metric | value |
|---|---|
| answered with a verified result | 119 of 138 (86%) |
| answered, entity found | 79 (66% of answered); 40 verified no match |
| found with distress status | 25 names (18 Dissolved, 7 Forfeited) plus 4 Merged Out; covering 1,169 board rows |
| answered before rate limit hit (lookups 0 to 121) | 119 of 122, the 3 misses were HTTP 500 |
| errors | 3 HTTP 500, 16 "rate limited" (lookups 122 to 137) |
| lookup time, no solve needed | median 4.2 s |
| productive tokens | 6 solves covered 119 answers, about 20 lookups per token (not 21+ as before) |
| token lifetime | roughly 3 minutes. Rejection page is a 67-byte response, after about 24 to 26 lookups |
| 2Captcha spend | $0.130 (balance 18.79334 to 18.66377) for 38 solves, $0.0034 each |
| of which wasted | 32 solves, about $0.11, burned in the rate-limit cascade |
| effective cost per answer | $0.0011 as run; about $0.00017 if no solves are wasted |

## What did not work
1. **Rate limit.** After about 17 minutes the site returned a 138-byte page: "You have reached the maximum number of searches within a minute. Please wait 60 seconds". The code treats any unrecognised page as "token rejected", so each lookup solved a fresh token (2 solves per lookup, 3 s solves) and posted again, which kept the lock on. 16 lookups failed and 32 solves were wasted before I killed the run. The run was not completed to 300, because continuing only buys more rate-limit errors.
2. **HTTP 500 on dirty names.** 3 names with HTML artifacts from the board (`...<br>CO TRUSTEES`, `O&#39;DELL`, `CONSTRUCTION &<br>RENOVATIONS`). These need unescaping and a `<br>` strip before search.
3. The failed lookups write nothing, so those rows stay in the queue and are retried (correct, but 500 names retry forever).
4. I did not save full records, so I did not apply the 119 answers to the board. Re-looking them up costs about $0.02. Nothing was written, so there was no `board_manifest.py --verify`.

## Rate-limit boundary
After a 2 minute rest I sent 16 searches on one fresh token at 3 to 6 s spacing (about 14 per minute): zero limiting. In the run, the cascade after each token expiry fired a fresh search within seconds. So the limit is above about 14 searches a minute, and the run hit it when a retry burst pushed it over. I did not find the exact threshold.

## Recommendation
- **Cap: `SC_SOS_ENTITY_MAX=120`** per run once the two fixes below land. That is about 6 tokens, about 12 minutes, about $0.02. 6 runs a day gives 720 names/day, so 42,905 names takes about 60 days. 
- Do not exceed that before fixing: with the current code, a cap above roughly 120 reaches the rate-limit cascade.
- Until the fixes land, use **40** (the previous report's number): it fits inside 2 tokens, no rate limit seen at that size.
- Fixes needed in `sc_sos_entity_http.py` (I did not edit code, as asked):
  1. In `parse_results`/`search`, detect "maximum number of searches" and sleep 65 s, then retry without re-solving. Cap spend at, say, `max_solves` = ceil(cap/20)+2.
  2. Pause at least 5 s per lookup (about 10 per minute) instead of 1.5 s.
  3. Unescape HTML entities and replace `<br>` with a space in `search_term`.
- Cron line (owner to apply; I did not touch crontab):

```
0 */4 * * * cd /Users/cashhigh/foreclosure-scraper && BOARD_PATCH_ALLOW_LARGE=1 SC_SOS_ENTITY_MAX=40 .venv/bin/python3 scripts/run_sc_sos_entity.py --http >> logs/run_sc_sos_entity_cron.log 2>&1
```
Change 40 to 120 after fixes 1 to 3.
