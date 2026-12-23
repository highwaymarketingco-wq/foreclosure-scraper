# NC SoS business-entity lookups through the 2Captcha Turnstile path (2026-12-21)

Result: it works. 18 of 20 sampled LLC names came back with a correct SoS record (entity name, status). 1 was a real "no record", 1 was blocked and never answered. Cost is under a cent for the whole test.

## What I checked first (so nothing was repeated)
- `git log`: sos_agent hand-offs run daily (3,463 entities resolved by 2026-12-20) using the Scrapling stealth path; `4b35ba46c` added a 2Captcha HTTP path for SC SOS only.
- `docs/DONE_LEDGER.md` line 971 and memory: Mecklenburg `sos_dissolution` backfill hit a "hard Cloudflare interactive-challenge wall" on 2026-11-11. That conclusion was reached without a solver. `docs/blocked_sources_forensic.md` still lists sosnc.gov as "works free, Cloudflare JS only"; that is stale for today (see below).
- `docs/reports/`: 12/21 ncnotices Turnstile report (token accepted, vendor never served a body; different site, not applicable here), SC SOS HTTP yield report (SC only). No earlier NC SoS 2Captcha test exists.
- Kanban history for `sos`/`turnstile` tasks: nothing on NC SoS with a solver.
- `logs/sos_agent_refresh.log` tail: the Mac sosagent job currently fails with `BoardIntegrityError` (listings_part_015 holds 17,500 rows, manifest says 12,500), so the free lane is not producing today regardless of Cloudflare.

## Findings about the wall
- Plain `curl_cffi` (chrome impersonation) from the Mac and `curl` from VM1/VM3: HTTP 403, `cf-mitigated: challenge`, managed challenge.
- Patchright on VM3 (headed under xvfb, datacenter IP, no proxy): does NOT pass on its own. It sits on "Verify you are human" for 30 s+ (screenshot checked). So the free lane is not passing on this host; the Mac sosagent depends on a residential IP.
- Challenge params (captured by patching `turnstile/v0/.../api.js` in flight to wrap `turnstile.render`): sitekey `0x4AAAAAAADnPIDROrmt1Wwj`, action `managed`, plus per-load `cData` and `chlPageData`.
- 2Captcha `method=turnstile` with sitekey, pageurl, userAgent, action, data (cData), pagedata (chlPageData) returned a token in about 10-16 s. Calling the captured `render` callback with the token cleared the challenge; the real search form loaded.

## Sample and numbers
Sample: 20 distinct Mecklenburg NC LLC owner/defendant names from the board, seeded random (`docs/reports/nc_sos_sample_20.json`). Caveat: drawn from the first ~18.7K rows streamed (400 distinct Mecklenburg LLC names), not the whole board. Read-only, `board_stream.iter_board_rows`, no board writes.

| outcome | count |
|---|---|
| Correct entity found (selector verdict `match`) | 18 / 20 (90%) |
| Answered, no such entity (MWREIF V APT Holdings LLC) | 1 |
| Blocked, no answer (BROOKLINE HOMES LLC, `blocked_after_submit`) | 1 |

Of the 18 matches: 14 Current - Active, 2 Admin. Dissolved (JVC Holdings, Orient Homes), 1 Revoked (Bellsouth Personal Communications), 1 Merged (Sam's Commercial Properties). Dissolved/revoked status is the useful distress signal.

Details:
- Lookup time about 7 s each when the session is clear. Cloudflare re-challenged every so often (3 times in about 20 lookups), each costing one solve and 40-50 s.
- ORIENT HOMES was blocked on the first pass and matched on the retry, so one re-run recovers some blocks. BROOKLINE was not retried.
- Run 1 did not finish (my 290 s shell timeout killed it at 15 names), so I ran the remaining names plus the one blocked name as run 2. Raw rows: `nc_sos_turnstile_probe_2026-12-21.jsonl` (run 1) and `..._part2.jsonl`.

## Cost
2Captcha balance: $18.80739 at start, $18.79579 at end, a $0.0116 drop. That includes about 3 solves while debugging, 3 in run 1 and 2 in run 2. About $0.0015 per solve by the balance. Plus ~0 for 20 lookups. Per resolved entity, about $0.0007 on solves.
Extrapolation (estimate, not measured): the ~5,100 never-screened Mecklenburg entities would need around 5,100 lookups x 7 s = ~10 h of one session and about 150-250 solves (one per ~7-20 lookups), so well under $1.

## What did not work
- Hooking `turnstile.render` with an init script (`add_init_script` or CDP `addScriptToEvaluateOnNewDocument`): either broke navigation (`ERR_NAME_NOT_RESOLVED` in patchright) or was overwritten by the challenge page. Patching api.js through a route worked.
- Free stealth on a datacenter IP: never cleared.
- `networkidle` never fires on the results page; wait on the navigation and a short sleep instead.
- Not tested: 5,000-name scale, residential proxy, whether Cloudflare's re-challenge rate rises with volume, profile-page detail fetch (agent/officers). This test only checked the search-result list (name, status, type).

## Recommendation
Wire this as the solver-assisted fallback inside the sosagent lane on a VM (headed under xvfb), 1 solve per re-challenge, retry once on `blocked_after_submit`. Do not claim the Mecklenburg SoS wall is a dead end: it is passable at about $0.0015 per solve. Separately the Mac sosagent job needs the board-integrity error fixed before it produces anything.

## Files
- `scripts/nc_sos_turnstile_probe.py` (new, read-only probe; run only on a VM)
- `docs/reports/nc_sos_sample_20.json`, `nc_sos_turnstile_probe_2026-12-21.jsonl`, `..._part2.jsonl`

No crontab changes, no push, no full board load, no board writes. Probe scratch files are in `/tmp/sosprobe` on VM3.
