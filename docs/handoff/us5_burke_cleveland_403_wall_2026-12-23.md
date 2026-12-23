# us5 (Burke / Cleveland NC ROD) 403 wall, characterised 2026-12-23

Probe: VM3 only, 6 requests, 60 s apart, 06:31-06:36 UTC (01:31-01:36 EST), plain curl, Chrome-like UA, no
cookies, headers and body signature only. No lookups. Prior quiet period: 3h20m.

| # | URL | result |
|---|---|---|
| 1 | us5.courthousecomputersystems.com/burkenc/ | **200**, real Burke ROD page, server: cloudflare |
| 2 | .../burkenc/realestatesearch.asp | **403** Cloudflare "Attention Required / Sorry, you have been blocked" |
| 3 | .../clevelandnc/ | **200**, real Cleveland ROD page |
| 4 | .../burkenc/application.asp?resize=true | **403** same Cloudflare block page |
| 5 | rod.orangecountync.gov/orangenc/ | **403** same block page (plain curl) |
| 6 | rod.orangecountync.gov/orangenc/realestatesearch.asp | **403** same block page (plain curl) |

## Wall type
- Cloudflare WAF block page (not a JS "Just a moment" challenge, not an origin 403). Server header `cloudflare`, `cf-ray` present.
- **Landing page is NOT refused. The app pages (application.asp, realestatesearch.asp, and by earlier evidence SearchService.asp) are.** So the VM3 IP is not banned outright.
- Structural, not a rate/reputation block from last night: the repo already records the same wall on the vendor's us3/us4/us5 hosts
  on 2026-10-07 (`rod/nc_cchs_classic.py` docstring, `HOSTED_WALLED`) and Craven/Randolph us5 "CF 403" on 2026-12-15
  (`docs/CAPTCHA_STATUS_2026-12-15.md`). The 12-22 Mac test requests did not cause it, though they could not make it better.
  A 200 on the landing page after 3h20m of quiet suggests no active IP penalty.

## Orange
- Orange's host is different (rod.orangecountync.gov, county domain, same Courthouse Computer Systems app, also behind Cloudflare).
- **Plain curl from VM3 gets the identical 403 block page on Orange too**, including its landing page (us5's landing was 200).
  So plain curl is blocked on Orange, yet the Orange detached loop (curl-cffi impersonation tier via `http_client.get_text_impersonate`)
  keeps working: it wrote 1550 -> 1600 (01:27 -> 01:37 EST) after my probe. Checked again 01:43: still running, no 403 entries.
  Read this as TLS-fingerprint gating on app pages, not a block that spread to Orange. I did not send further requests to Orange.
  Per the task rule I stopped all probing on this vendor family after request 6 and made no retries.
- Not determined (would need more requests than allowed): cookies or disclaimer step differences. Landing sets a cookie on us5.

## What a working lookup would need
1. Chrome TLS fingerprint (curl-cffi impersonation, as rod/cchs.py already tries for Burke/Cleveland) AND cookies from the landing page
   plus the disclaimer-accept page load before application.asp/realestatesearch.asp. Cleveland/Lincoln also needed a POST fallback (405) per HANDOFF item 95.
2. If impersonation still gets 403 on us5 (t_4f8161ac reported 403 from VM3 and via proxy for Burke, but the logs do not say which client tier), the
   only remaining free route is a real stealth browser (patchright) loading the landing page, accepting the disclaimer, and reading the page's own
   SearchService.asp XHR. That is a browser/challenge-defeat step and was NOT attempted here.
3. Open question to settle before building: which client tier t_4f8161ac used. A single impersonated GET of burkenc/realestatesearch.asp
   (after a landing GET for cookies) from VM3 would separate "fingerprint" from "IP/path rule". Not done, budget was 6.

## Follow-up t_4f22089f (2026-12-23 07:11-07:20 UTC): fingerprint vs structural SETTLED -> structural
Orange loop config (curl_cffi impersonate=chrome, one Session, GET root -> application.asp?resize=true -> realestatesearch.asp), from VM3, Burke:
1. VM3 direct: root 200; application.asp 403 Cloudflare "Attention Required" block page.
2. VM3 via DataImpulse proxy (us): root 200; application.asp 403, this time a "Just a moment" managed challenge.
3. VM3 patchright (headless chromium, same proxy): landing already "Attention Required", application.asp and realestatesearch.asp 403.
Extra: same curl_cffi call from the Mac (residential IP) to burkenc application.asp: 403 too (1 request). Orange root from VM3 with curl_cffi: 200 (plain curl got 403 earlier).
Conclusion: not a TLS-fingerprint problem (Chrome impersonation fails from datacenter, proxy and residential IPs; a real browser fails too). Cloudflare rule on us5.courthousecomputersystems.com app paths. Orange differs by host configuration: county-domain host with different CF rules, passes impersonation; the Orange loop runs on the Mac, not VM3.
Trial NOT run (0 Burke, 0 Cleveland lookups, no board write). Stopped at 3 further attempts. Orange unaffected (no 403s from loop).
Working path would need: solving the Cloudflare managed challenge with a human-like headed browser on a clean residential IP (2Captcha Turnstile/CF challenge method), unproven; or a county-hosted alternative. Not attempted.
