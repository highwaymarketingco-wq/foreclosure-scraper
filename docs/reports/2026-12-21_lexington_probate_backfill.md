# Lexington SC probate backfill (t_3c12dddf)

Code: src/foreclosure_scraper/lexington_probate_backfill.py, scripts/lexington_probate_backfill.py, tests/test_lexington_probate_backfill.py (17 pass).
Path: lex-co.com ProbateSearch HTTP API, v2 reCAPTCHA via 2Captcha, polite pacing with backoff on rate limits. A failed or truncated lookup writes no marker (row stays selected, i.e. "not searched").

## Numbers
- Lexington rows on board: 32,885. Dry run first: 2,006 index matches, 30,861 none, 18 without an owner string (not searched).
- Screen batches: 4 batches, 32,833 patches, each its own board lock hold (226-351 s), not_found 0.
- Representative lookups: 2,089/2,089 cases answered; final reps batch wrote 1,996 row patches, not_found 0.
- Spend: about $0.012 in this final pass (1 solve), well under the $3 cap. Earlier passes: 2 solves, about $0.006.
- Second pass dry run: 32,827 of 32,885 finished, 0 needs_reps. Zero finished rows reselected.
- Not finished (58): 18 no owner string (by design not searched) and 40 rows that were screened but could not be written: the 6 patch keys (addr:/url: keys) were dropped by the board writer as not matching a board row, so they stay selected. Left for a follow-up fix to key resolution.
- Board is now board.db (write_seq 2 -> 115 across the cutover and writes). board_manifest --verify no longer applies per the cutover notice; verified by board_db.py status and the second-pass scan, which reads from the DB.
