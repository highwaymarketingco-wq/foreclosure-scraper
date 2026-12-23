# Lexington SC probate via the HTTP API (t_43790711, 2026-12-21)

## Verdict
**The HTTP path works.** Proven live today with 2Captcha. The inventory's "v3 token, button not found" was wrong on the type: the lex-co.com widget is a plain reCAPTCHA **v2** checkbox (`<re-captcha>` from ng-recaptcha, sitekey `6Ldd7xEsAAAAAIbNh5oMCrsEu4c-p4JpqHzDIWR3`, read from `main-*.js`). No browser is needed.

Flow (all verified): 2Captcha `userrecaptcha` (v2) -> `POST /probatesearchapi/api/token {"response": tok}` returns 200 and a JWT -> `GET /Estate?first=&last=` with `Authorization: Bearer`. The existing `scrapers/counties_sc/lexington_probate.py` already had this flow; it was never recorded as run.

## What I checked first
Inventory report, DONE_LEDGER (Lexington rows: only wall/low-yield cells, no probate fetch), `LEXINGTON_PROBATE_RECAPTCHA_STATUS_2026-11-24.md` (audio path blocked by Google, not the HTTP path), `enrichment_probate_spartan.py` (the template for matching a whole decedent index to the board), gap matrix 12/21 (the 31,999 is the `probate` signal's applicable Lexington rows, 0 checked).

## Numbers
- v2 solve: 84 to 89 s each, 3 solves today, all accepted by `/token`. I did not try v3 (v2 already works).
- Cost: about $0.003 per solve (balance 18.787 -> 18.778 over the day's probes; the balance readout lags, so treat as approximate). One solve gives a 1 hour bearer. The whole job needs 1 solve.
- **A blank search returns every estate in one answer**: `first=&last=` gave 53,258 estates (13.2 MB, one request). `last=Smith` 882, `last=Z` 140. No cap hit (not a round number).
- Estate fields, whole index: caseNumber 100%, decedentName 100%, dateOpened 100%, caseStatus 100%, dateOfDeath 98.6%, caseType 78.8%, dateOfBirth 76.8%. Cases per year 2020 to 2026: about 1,800 to 2,250.
- 20-case sample (random, case year 2015 or later, seed 1221, `data/probate_index/lexington_reps_sample.json`): `/Estate/representatives?caseNumber=` answered 20/20 with 21 rep rows. prName 18/21, prAddress 18/21, attorneyName 7/21, attorneyPhone 5/21. Estate fields 20/20 except DOB 19/20. 20 lookups cost nothing extra (same bearer).
- Representatives are a per-case call. I did not run it for all 53K cases.

## Dry run: the board backfill (read-only, nothing written)
Read the 32,885 Lexington SC board rows (streamed, 42 s, no full load) and matched owners to the index with the same `DecedentIndex`/`stamp()` rules the Greenwood/Newberry/Calhoun enricher uses (`scripts/lexington_probate_match.py`).
- Rows lacking the field (no probate_index_match, no probate case number): 32,885 of 32,885.
- Owner strings present: 32,867 matched against the index (18 had no owner string).
- **`raw.probate_index_match` would be stamped on 2,005 rows** (1,995 distinct dedupe keys after collisions). Top fit: full name 338, middle initial 716, given+surname only 951.
- **`raw.probate` (case number) would be promoted on 197 rows**, only where the row already shows a death signal.
- So the real fill is about 2K match rows and 197 promoted leads, not 31,999. The 31,999 is the number of rows the county can now be **screened** against (a complete index lets the screen ledger say "screened, none found" for the other ~30.9K). The ledger screen needs the run stats `screened={"probate": ["SC|Lexington"]}`; I did not wire that, so the cube will not move until it is.
- The 951 given+surname fits are weak (a name is not an identity). They get stamped as evidence only; promotion uses the existing firm-or-unique rule.

## What did not work / caveats
- The earlier `v3` and "button not found" lines are moot: wrong type, wrong path.
- I did not apply the patch. The board has other writers right now (VM-sync and vacant-landuse jobs holding the board lock), and the match quality of the 951 thin fits has not had a spot check by a person.
- Not done: screen-ledger wiring, a representatives pass for the matched cases (about 2K lookups, free), registering Lexington in `enrichment_probate_spartan.PORTALS` or a cron.

## Files
- `scripts/lexington_probate_index.py` fetches the index (solve, token, all estates, optional rep sample). Writes `data/probate_index/lexington.json` (Spartan cache shape), `lexington_detail.json`, `lexington_reps_sample.json`.
- `scripts/lexington_probate_match.py` dry run by default; `--out` saves patches; `--apply` writes via `patch_existing_rows`.
- To apply: `scripts/with_board_lock.sh lexington_probate -- .venv/bin/python scripts/lexington_probate_match.py --apply` (rows already carrying the field are skipped).
- Not changed: crontab, git, board.
