# scpublicnotices.com notice bodies: Turnstile solved, body not served (2026-12-21)

Result: the notice body is not obtainable by solving the CAPTCHA. 10/10 tokens accepted, 0/10 bodies. I built nothing beyond the probe.

## Checked first
- `docs/reports/2026-12-21_captcha_walled_inventory.md` (rank 3: "run 5 notices through the ncnotices probe pattern before building anything") and the ledger line for walls_register card `sc_notice_body`.
- scpublicnotices.com runs the same South Carolina Press Association platform as ncnotices.com: `Details.aspx?ID=`, ASP.NET form, button `btnViewNotice`, and the same Turnstile sitekey `0x4AAAAAADs-29tdUBxeI6cO`.

## Test
`scripts/scpublicnotices_detail_probe.py` (copy of the ncnotices probe, domain and sample source changed; curl_cffi, no browser). 10 random notices from `docs/handoff/stealth_leads/counties_sc.sc_public_notices.000.jsonl` with no street address (Foreclosures and Notice to Creditors; Richland, Barnwell, Sumter and others). Raw results: `docs/reports/scpublicnotices_detail_probe_2026-12-21.jsonl`.

| step | count |
|---|---|
| GET detail page 200 with viewstate | 10/10 |
| Turnstile token from 2Captcha | 10/10 |
| POST accepted (no "complete the challenge" error) | 10/10 |
| Notice body (`lblContentText`) non-empty | **0/10** |

All 10 responses return "Sorry, there was a problem loading the search results page." Identical to ncnotices (0/20). The Google CAPTCHA mentioned in the card did not appear on the page; only the Turnstile box did.

Cost: about $0.03 of the $2 cap.

## Conclusion
Same vendor-side failure as ncnotices, so the same platform serves no body after the gate to scripts. Not tested: a real browser on the VM with an injected token (no VM access here, no local browsers). Earlier NC browser attempts failed the same way, so it is unlikely to help. Do not spend more 2Captcha credit on notice bodies. The list-page preview text stays the only source.

## Not changed
No board writes, no crontab, no push. New files: this report, the probe script and its jsonl.
