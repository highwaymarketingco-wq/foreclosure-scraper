# CAPTCHA / Turnstile / WAF walled source inventory, 2026-12-21 (task t_62f26863)

Read-only. No network calls, no board load, no board writes, no crontab change, no push. Everything below is computed from files already on disk (listed in "What I checked"). Nothing was re-tested live, so "tried" means "a prior run or doc says so", with the date.

## How the row counts work (read this first)

Two different counts exist and they do not add up to each other:

- **Punchlist (listing-level, exact).** `docs/handoff/wall_punchlist_summary.json` (generated 2026-12-21 13:27, board 987,081 rows): 50,149 board listings are in category `wall`, 134,313 more are `uncovered` (a build gap, not a wall). Wall listings by path: divorce_sc_wall 29,096; sc_lien_registries 8,800; nc_est 4,683; sc_publicindex 4,500; sc_notice_body 2,478; nc_sp 484; brock_scott_waf 108. (The paths sum to 50,149.)
- **Gap matrix (county-level, an upper bound).** `docs/gap_matrix/gap_list_2026-12-21.csv`, rows whose `gap_class` says CAPTCHA, Cloudflare/WAF bot check, or client challenge. "Rows" below = for each source host, the sum over counties of the largest applicable-row count in that county (so a county is counted once, not once per column). It is the number of board rows in that county the source would help, not the number of records in the source. The raw per-cell total is 3x to 4x larger because one county is counted once per missing column; I did not use it.

The wall list does not tell you which wall is solvable. Most of the large "walled" numbers are not CAPTCHAs at all (see section 4).

## What I checked (so nothing already done is repeated)

- `git log`: commits since 12/01 touching captcha/turnstile/waf/ccs/lexington/charleston. Relevant: fa4373293 (NC eCourts WAF via 2Captcha amazon_waf), 4b35ba46c (SC SOS HTTP+2Captcha), c64662a1b, 241cfbbb3/517108284 (SC SOS runner).
- `docs/HANDOFF.md`, `docs/DONE_LEDGER.md` (wall entries), `docs/CAPTCHA_STATUS_2026-12-15.md` (last full per-source 2Captcha status), `docs/captcha_walled_work_plan_2026-11-11.md`, `docs/blocked_sources_forensic.md`, `docs/walls_register.json` (41 cards, 18 kind A).
- `docs/reports/` from today: `2026-12-21_nc_ecourts_foreclosure_sp.md`, `2026-12-21_ncnotices_detail_turnstile.md`, `2026-12-21_sc_sos_entity_http_yield.md`.
- Prior kanban tasks (from the task context): t_eece2add (SC SOS), t_9689054d (NC eCourts SP), t_5b844c08 (VM health), t_1d9a5395, t_c015a77b. I did not see the kanban DB beyond that list.
- `docs/handoff/stealth_leads/counties_sc.sc_rod_walled.000.jsonl` for actual output: Beaufort 269, Jasper 8, Clarendon 3 rows.

## 1. Already tried with 2Captcha (do not repeat)

| Source | Board rows (gap, county-deduped) | Punchlist rows | 2Captcha result | Date / evidence |
|---|---|---|---|---|
| NC eCourts Smart Search, estates + special proceedings (`portal-nc.tylertech.cloud`, AWS WAF) | 27,867 | nc_est 4,683; nc_sp 484 | **Works.** WAF cleared with `amazon_waf`, one solve per session, curl_cffi only. Estates browserless path live-verified; foreclosure SPs enumerated: Buncombe 12 / Wake 71 in 30 days, no cap hit. Remaining work is scheduling it, not unlocking it. | 12/19 fa4373293; 12/21 nc_ecourts_foreclosure_sp report |
| SC Secretary of State entity search (reCAPTCHA v2) | 25,843 (46 counties, `sos_dissolution`) | not in wall list | **Works over HTTP.** 33/33 lookups answered on 2 probes, 1 solve served 21+ lookups. Audio/Groq path (what cron runs): 78% real answers, 22% unsolved but logged as not_found. Cron does not pass `--http`. 82,635 entity rows still have no lookup (42,905 distinct names, about 2,050 solves). | 12/21 sc_sos report |
| ncnotices.com notice body (Cloudflare Turnstile) | 71,014 (25 counties, heir/quiet-title columns) | nc_notices_counties 2,287; ncnotices 38 | **Solves, but useless.** Token 20/20 accepted, notice body 0/20. Server returns "problem loading the search results page" after the gate passes. Looks vendor-side. Not ruled out: a real browser on a VM with the token injected. | 12/21 ncnotices report |
| Beaufort SC ROD (reCAPTCHA) | 390 | in sc_rod_walled | **Producing.** 269 rows in the handoff file. | handoff jsonl |
| Chester SC jail roster (JailTracker image CAPTCHA) | n/a (roster rows) | n/a | **Works.** 88 scraped, 17 kept. | 12/17, HANDOFF item at line 1049 |
| Columbus NC tax (webtaxpay Turnstile) | 1,341 | n/a | Solved by human-like mouse on the VM, not by 2Captcha. 3,771 unpaid bills, 4/4 runs. | 12/04 |

## 2. Tried with 2Captcha, token solved, but the step after it failed

These are the ones that look like "CAPTCHA" in the matrix but are not CAPTCHA-limited any more. Last status is the 12/15 doc; I found no later fix in git or the done ledger unless noted.

| Source | Board rows | What happened | Open conflict |
|---|---|---|---|
| CCS (Courthouse Computer Systems) us5 / us6: Craven, Greene, Harnett, Randolph, Stokes, Jasper | us5 9,834; us6 7,854 | reCAPTCHA solved in about 3 s, then the ExecuteSearch POST returns Cloudflare 403. | My memory notes say patchright + US proxy + Cloudflare pre-solve got CCS through. The handoff shows only Jasper 8 rows. Treat as unresolved, verify on a VM before queuing. us4 (Turnstile) is recorded as a hard wall: 2,829 rows. |
| Wake ROD (`rodrecords.wake.gov`, reCAPTCHA v2) | 16,857 | Solved in 42 s, then search fields missing (Tyler UI changed). | Selector fix, not a CAPTCHA problem. |
| Lexington SC probate (`lex-co.com`, reCAPTCHA v3) | 31,999 | v3 token solved in 57 s, search button not found (12/15). | My memory says the HTTP API path (token, POST /api/token, Bearer, GET /api/Estate) was solved and 32K reachable. I found no handoff or board output for it in this review. Needs one VM run to settle. |
| Iredell ROD (`cotthosting.com`) | 6,757 | Page load timeout before CAPTCHA. | Not CAPTCHA-limited. |

## 3. Untried with 2Captcha, and a real CAPTCHA or Turnstile: the queue, ranked by rows

Ranking uses county-deduped board rows from the gap matrix. "Wired" = the solver call exists in code but no run was recorded.

| Rank | Source | CAPTCHA type | Board rows | Evidence it is untried | Note |
|---|---|---|---|---|---|
| 1 | NC tax portals: Lincoln 2,908; McDowell 4,095; Cleveland 2,415; Burke 2,571; Caldwell 1,503 (`lincolncountytax.com`, `bttaxpayerportal.com`, `clevelandcountytaxes.com`, `lrcpwa.ncptscloud.com`, `caldwellcountynctax.com`) | Google reCAPTCHA (Avalon / PTS Cloud). 12/15 doc also lists Avalon as "Google CAPTCHA + 403" | **13,492** | Only probe scripts (`test_turnstile_lincoln.py`); no recorded scraper run | The 12/15 doc says Avalon also has a 403 behind the CAPTCHA. Probe one county first. |
| 2 | Brunswick NC ROD (`brunswick-live.inttek.net`) | Image math question | **7,077** | 12/15: "not solved, needs image solver" | `math_captcha.py` exists in src (local solver). Check it before paying for 2Captcha image solves. |
| 3 | SC scpublicnotices.com notice bodies (`sc_notice_body`) | Cloudflare "Verify you are human" plus Google CAPTCHA | punchlist **2,478** (gap matrix has no host row) | No 2Captcha run on record | Same shape as ncnotices, where the body failed after a passing token. Expect the same risk. Run the ncnotices probe pattern on 5 notices before building anything. |
| 4 | Bertie NC tax (`bertie.webtaxpay.com`) | Cloudflare Turnstile | **2,283** | webtaxpay Turnstile was solved for Columbus by browser mouse only; never with 2Captcha | Same vendor as Columbus, so the Columbus path likely transfers. Haywood, Mitchell and Yancey are on the same vendor and have no row counts in the matrix. |
| 5 | Georgetown SC tax (`georgetowncountysctax.com`) | reCAPTCHA v2 | **2,138** | "Wired, test needed" (12/15) | Dorchester is the same vendor family, no row count in the matrix. |
| 6 | SC JailTracker rosters: Greenwood, Orangeburg, Williamsburg, Charleston inmatesearch | Image / reCAPTCHA | not measured on the board. Greenwood source reports 41,585 roster rows (ledger 12/04) | Declined in 12/04 as "CAPTCHA wall"; Chester (same vendor) was later built with 2Captcha | Charleston's 12/04 entry was corrected as a false-positive platform match. Check each before assuming. |
| 7 | Unclaimed property sites (3 sites) | Cloudflare Turnstile | no row count | no run | Low value, 0 board rows quantified. |
| 8 | qPublic / Schneider and ArcGIS property cards: Florence + Colleton 7,037; Orangeburg 4,833; Newberry 2,082; Lancaster 1,442; Edgefield 1,029 | "Cloudflare check". Managed challenge vs Turnstile is not established | **16,423** | No run | If it is a managed challenge ("Just a moment..."), 2Captcha Turnstile does not apply. Probe the page for a Turnstile sitekey first. |

Total for ranks 1, 2, 4, 5 (clear CAPTCHA/Turnstile with measured rows): 13,492 + 7,077 + 2,283 + 2,138 = **24,990 board rows**. Add rank 8 only if a Turnstile sitekey is found: +16,423.

## 4. Classed as walled but 2Captcha does not apply

These are most of the "walled" row mass. Do not queue them in the CAPTCHA lane.

| Source | Board rows | Why not CAPTCHA |
|---|---|---|
| York SC county site (`yorkcountysc.gov`) | 81,966 | Cloudflare "Attention Required" block page (403) to scripts. No challenge to solve. Largest single number in the matrix, and the least suitable for this lane. |
| ncnotices body, see section 1 | 71,014 | Gate passes, body never loads. |
| Gaston ROD (`deeds.gastongov.com`) | 25,370 | Matrix says Cloudflare "Just a moment". HANDOFF line 63 says Gaston ROD lien search was resolved free with headless Playwright, no CAPTCHA. The matrix entry looks stale. Verify before any work. |
| Rutherford, Lee, Polk, Moore, Wilson, Edgecombe, Halifax, Avery, Aiken, Kershaw tax/ROD sites | 156,109 for all 13 bot-check hosts together (includes York, Gaston and Charleston, which are also listed separately in this table) | Bot check / datacenter-IP 403 (`dc_ip_block` card, 12,000 parcels in Rutherford, Edgecombe, Lee, Avery). Patchright / residential egress lane, not a token. |
| Charleston SC tax (`sc-charleston.publicaccessnow.com`) | 14,008 | 12/02: query-quota wall. 12/17: parser built, "no captcha involved" (t_e3ab5294). The 12/15 doc's "Turnstile, wired" is superseded. |
| SC Public Index (F5/Shape client challenge) | punchlist 4,500; matrix 837 | JS bot detector, not a CAPTCHA. Attorney cleared the terms; the block is technical. |
| SC lien registries (DEW etc.) | punchlist 8,800 | SPA that hands its search key only to its own rendered page. The DEW script header says CAPTCHA-free. |
| SC divorce (`divorce_sc_wall`) | punchlist 29,096 | No bulk feed. FCCMS is name-lookup only. Structural, not a challenge. |
| SC probate.net (Aiken, Bamberg, Barnwell), Brock & Scott WAF | not in matrix; Brock & Scott 108 | Load-balancer 403 / WAF block. |

## 5. What did not work, plainly

- ncnotices detail pages: 20/20 Turnstile tokens accepted, 0/20 bodies. About $0.06 spent for nothing. More 2Captcha credit will not help.
- CCS us5/us6: reCAPTCHA solves fine. The wall is Cloudflare on the next request, and 2Captcha does not touch that.
- Wake and Lexington: the token step worked; the page logic after it did not. Fixing those is scraper work, not solver work.
- The SC SOS cron: it never ran the working HTTP path. 78% real answers, and the same 10 names retried every run.
- This inventory is not live. Statuses come from docs dated 11/11 to 12/21. Three of them (CCS, Lexington, Gaston) conflict with other evidence in the repo, flagged above.

## 6. Suggested queue for the lane

1. Not a new solve: switch SC SOS cron to `--http` with `SC_SOS_ENTITY_MAX=40` (owner action, crontab is out of scope here). Biggest proven yield (82,635 rows waiting).
2. One VM probe each to settle the three conflicts: Lexington HTTP API, CCS via patchright+proxy, Gaston ROD.
3. Probe the Avalon/PTS group (13,492 rows) with one county, using the ncnotices probe pattern (does the body come back after a passing token).
4. Brunswick (7,077): try `math_captcha.py` locally first.
5. Bertie webtaxpay (2,283) and Georgetown (2,138).
6. Before spending on scpublicnotices bodies, run 5 notices through the ncnotices probe pattern.
7. Check qPublic for a real Turnstile sitekey (16,423 rows at stake) before any solver work.

Not changed: no board writes, no scraper code, no crontab, no push. Only this report was created.
