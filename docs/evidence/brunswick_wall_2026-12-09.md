# Brunswick NC liens wall re-verification, 2026-12-09

Portal: https://brunswick-live.inttek.net/ (Inttek RecordingPRO, Register of Deeds)
Probe: one plain GET (curl, browser UA). No solving or bypass attempted.

Result: STILL WALLED. Real CAPTCHA, not a WAF.
- HTTP 200, Server: Apache. No Cloudflare/WAF headers, no challenge page, no cookie wall on the landing GET.
- Login is no longer required ("Login and password no longer required!"), but the entry
  form (POST multipart to ./index.ntk?s=<token>) contains a fieldset.captcha with field
  captcha_response.
- CAPTCHA type: text-math question ("one plus three") where each word is a separate
  116x55 PNG served from getpng.php?a=N&b=M (images change per load). Human must type the number.
- Not rate-limiting or session wall at this stage; the CAPTCHA is the single gate.
- Prior verdict (round3 findings 2026-12-04) confirmed accurate. Not free-and-open.
Evidence: brunswick_inttek_home_2026-12-09.html, _headers_, brunswick_captcha_word1_2026-12-09.png
Not tested (out of scope): whether the CAPTCHA gates every search or only session start.
