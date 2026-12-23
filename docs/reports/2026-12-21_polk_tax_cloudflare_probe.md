# Polk NC tax: do rows without a detail_id need a CAPTCHA lane? (2026-12-21)

Task t_1130e84d. Tested from: Mac (residential IP), plain `curl_cffi` Chrome impersonation, no browser, no solver. Spend: $0. No board writes (board read through board_stream; `board_db.py status` showed 1,009,099 rows, read-only use).

## Result: not walled today. No CAPTCHA, no browser needed.

- `GET cms.revize.com/revize/apps/polkcounty/searchtaxrecord.php` returned 200 and the real form (2,998 bytes). No "Just a moment", no "blocked".
- `POST searchingtaxrecord.php` (fields ReportGroupDescription, TaxYear, BalanceDue, SearchColumn=Name, SearchText="LAST FIRST") returned real result grids for 15 of 15 sampled rows (200, 4 KB to 87 KB, existing `_ROW_RE` parses them). Results include every tax year back to 2017, so multi-year history is available, not just the current year.
- Matching by owner name (+ description overlap) found a live bill for 14 of 15 sampled rows. `taxdetail.php?id=<fresh id>` returned Status, Total Due, owner (all 14 owners matched). The one miss (WALKER DOUGLAS, unpaid filter) had 0 unpaid rows, i.e. probably paid since.
- The earlier wall (2026-10-07 "blocked" page, nodriver/Xvfb workaround in `polk_tax.py`) is no longer reproducible from this lane. It was a bot rule on headless/scripted fingerprints; the Chrome-impersonated TLS fingerprint passes now. Not re-tested from the VM.

## A bigger finding: the stored detail ids are stale

Board rows: 2,618 polk_tax rows (996 with `raw.polk_tax_search.detail_id`, 1,622 without). Every row, both groups, carries `taxdetail.php?id=N` in `source_url`.

Re-fetching those ids today: owner on the county page matches the board owner in 1 of 15 rows WITH a detail_id and 0 of 15 without. Example: id 6062 was MARTIN TODD (Mountain Lakes Dr) on 2026-10-12; today it is SHIPMAN DEMARCUS DAVVON (Ivy Turn). The county renumbers or reassigns ids (bills re-issued per year). So:

1. `tax_lien_polk.py` re-reads a stored id and so very likely reports a different person's bill as "confirmed/stale" for most of its 996 rows. Its parcel cross-check only helps when the row has a parcel, and these rows have `parcel_id` null. Treat existing Polk tax_lien verdicts as unreliable until rebound. I did not change them (no board writes).
2. The "1,622 need Cloudflare" premise is also moot: they are reachable the same way as the 996.

## What a full run needs

- Rows: 2,618 (all polk_tax). Per row: one name POST (about 1.5 s throttled) plus one detail GET for the matched bill; dedupe by surname+first name (many rows share owners). Roughly 1 to 1.5 hours single-threaded.
- No solver, no proxy, no browser. Needs `curl_cffi`, session cookie from the form GET, 1.5 s spacing.
- Bind rule: owner tokens all present in result name, then description overlap to choose the bill; keep the current-year unpaid row; write `current_tax_bill` and, from the multi-year grid, unpaid years. Rows with no unpaid match get `paid_or_not_found`, never a guess.
- Write via `board_db` patches under the board lock (not done here).

Probe: `scripts/probe_polk_tax_search.py <out.json>` (read-only). Raw sample output: 14/15 resolved.
