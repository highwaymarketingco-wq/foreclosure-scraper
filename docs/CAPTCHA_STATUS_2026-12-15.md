# CAPTCHA Sources Status Report - December 15, 2026

## EXECUTIVE SUMMARY

Out of the comprehensive list of CAPTCHA sources, here's the current status:

### ✅ FULLY WORKING (Verified with Execution)

| Source | Scraper | Rows | Notes |
|--------|---------|------|-------|
| **Durham NC ROD** | nc_rod_captcha | 2,000 | No CAPTCHA, just disclaimer |

### ⚠️ 2CAPTCHA SOLVES BUT POST-CAPTCHA FAILS

| Source | Issue | Root Cause |
|--------|-------|------------|
| **Wake County NC** | Search fields not found after CAPTCHA | Tyler platform UI changed |
| **Craven/Greene/Harnett/Randolph/Stokes NC (CCS)** | 403 on ExecuteSearch AJAX | Cloudflare WAF blocks POST |
| **Jasper SC (CCS)** | Same as NC CCS | Cloudflare WAF blocks POST |

### ❌ CAPTCHA NOT SOLVED

| Source | Issue | Fix Needed |
|--------|-------|------------|
| **Brunswick NC** | Image math CAPTCHA | 2Captcha image solver |
| **Iredell NC** | Timeout on page load | Unknown |
| **Charleston SC Tax** | Cloudflare Turnstile | 2Captcha Turnstile (wired but untested) |
| **Georgetown/Dorchester SC Tax** | reCAPTCHA v2 | Wire 2Captcha |
| **Lexington SC Probate** | reCAPTCHA v3 | Solver wired, needs search button fix |

### 🚫 BLOCKED (Beyond CAPTCHA)

| Source | Blocker |
|--------|---------|
| **NC eCourts (Estates/Divorce/etc)** | HTTP 405 / AWS WAF grid |
| **NC CCS county_sweeps (10 counties)** | Cloudflare Turnstile |
| **NC Catalis Avalon (5 counties)** | Google CAPTCHA + 403 |
| **NC webtaxpay Turnstile (4+ counties)** | Cloudflare Turnstile |

---

## DETAILED STATUS

### NC Register of Deeds — nc_rod_captcha.py

| County | URL | CAPTCHA Type | 2Captcha | Post-CAPTCHA | Status |
|--------|-----|--------------|----------|--------------|--------|
| Wake | rodrecords.wake.gov | reCAPTCHA v2 | ✅ Solved 42s | ❌ Search fields missing | **FIX NEEDED** |
| Durham | rodweb.dconc.gov | None | N/A | ✅ Works | **WORKING** |
| Brunswick | brunswick-live.inttek.net | Image math | ❌ | N/A | **FIX NEEDED** |
| Iredell | iredellnc.courthousecomputersystems.com | reCAPTCHA v2 | ⏳ | Timeout | **FIX NEEDED** |
| Craven | us5.courthousecomputersystems.com/CravenNC2 | reCAPTCHA v2 | ✅ Solved 3s | ❌ CF 403 | **BLOCKED** |
| Greene | greenenc.courthousecomputersystems.com | reCAPTCHA v2 | ✅ | ❌ CF 403 | **BLOCKED** |
| Harnett | us6.courthousecomputersystems.com/HarnettNC | reCAPTCHA v2 | ✅ | ❌ CF 403 | **BLOCKED** |
| Randolph | us5.courthousecomputersystems.com/RandolphNC2 | reCAPTCHA v2 | ✅ | ❌ CF 403 | **BLOCKED** |
| Stokes | us6.courthousecomputersystems.com/StokesNC | reCAPTCHA v2 | ✅ | ❌ CF 403 | **BLOCKED** |

### SC ROD — sc_rod_walled.py

| County | URL | CAPTCHA Type | 2Captcha | Post-CAPTCHA | Status |
|--------|-----|--------------|----------|--------------|--------|
| Jasper | us6.courthousecomputersystems.com/JasperSC | reCAPTCHA v2 | ✅ | ❌ CF 403 | **BLOCKED** |

### SC Tax — sc_tax_walled.py

| County | URL | CAPTCHA Type | 2Captcha | Status |
|--------|-----|--------------|----------|--------|
| Charleston | sc-charleston.publicaccessnow.com | Turnstile | Wired | **TEST NEEDED** |
| Georgetown | georgetowncountytaxesonline.com | reCAPTCHA v2 | Wired | **TEST NEEDED** |
| Dorchester | dorchestercountytaxesonline.com | reCAPTCHA v2 | Wired | **TEST NEEDED** |

### SC Probate — lexington_probate.py

| County | URL | CAPTCHA Type | 2Captcha | Status |
|--------|-----|--------------|----------|--------|
| Lexington | lex-co.com/ProbateSearch/estates | reCAPTCHA v3 | ✅ Solved 57s | Search button not found |

---

## RECOMMENDED ACTIONS

### Quick Wins (Fix Today)

1. **Brunswick NC** - Wire 2Captcha image solver for math CAPTCHA images
2. **Wake NC** - Fix Tyler search field selectors after CAPTCHA solve
3. **Lexington SC** - Fix Angular search button selector
4. **Test Charleston/Georgetown/Dorchester** - Already wired, just need verification

### Requires External Service

1. **CCS Counties (NC + SC)** - Cloudflare WAF on AJAX requires:
   - Residential proxies (Bright Data ~$15/GB)
   - Web Unblocker API (ZenRows, Scrapfly)
   - FlareSolverr self-hosted

2. **NC county_sweeps Turnstile** - 2Captcha Turnstile solver ($0.003/solve)

3. **NC Catalis Avalon** - API bypass or residential proxy

### Not Worth Pursuing

- NC eCourts - HTTP 405 hard wall, documented dead-end
- Beaufort SC ROD - SSL cert expired + reCAPTCHA
- Darlington RecordHub - Requires paid account
