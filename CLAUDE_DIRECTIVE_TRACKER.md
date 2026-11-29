# 🎯 CLAUDE'S DIRECTIVE - EXECUTION TRACKER

**Date Started:** 2026-11-29 Evening  
**Source:** Claude's hermes_directives_2026-11-29.md (252 lines)  
**Goal:** Get ALL 8 priority items working with execution proof

---

## PRIORITY LIST (By Row Count)

### 1. ✅ NC NOTICES.COM (119.7K rows) - GRID SEARCH WORKS!

**Status:** Grid search + preview parsing WORKING  
**Testing:** Process proc_53409fbd0d1b running full scraper test

**What Works:**
- ✅ County checkbox selection (18 of 20 counties)
- ✅ Grid search (5 pages foreclosure + 3 pages tax results)
- ✅ Turnstile auto-verifies invisibly 
- ✅ Preview parsing (300-char grid preview)

**Known Issue (per Claude):**
- ❌ Detail fetch fails 14/14 times with backend ASP.NET error
- Note: "Sorry, there was a problem loading the search results page"
- Happens AFTER Turnstile resolves (token is valid)
- Separate backend bug, not CAPTCHA issue

**Next Step:**
- Confirm grid search extracts listings successfully
- Document that detail fetch fails with valid token (proves it's backend bug, not CAPTCHA)
- If grid preview has enough data (caption, case number, county, party), that may be sufficient

---

### 2. 🔄 TYLER PROBATE / NC eCourts (32.6K rows) - DIAGNOSE CAP

**Status:** Building diagnostic test  
**File:** test_tyler_cap.py

**What Already Works (per Claude):**
- ✅ Puzzle solving with Gemini vision (enrichment_waf_oss.py)
- ✅ Solving accuracy is good
- ✅ Full scraper pipeline exists (nc_ecourts_estates.py)

**The Problem:**
- ❌ Hard capped at 20 solved puzzles per run
- ❌ Solving perfectly still stops after 20
- ❌ Not a solve-accuracy issue

**Task (per Claude):**
- Diagnose cap itself: per session? per IP? per cookie? AWS-side?
- Find if fresh session/IP/cookies raises or resets it
- Do NOT spend time on puzzle accuracy

**Next Step:**
- Run diagnostic test
- Try fresh session after wait period
- Document cap behavior

---

### 3. 🆕 CHARLESTON ROD (27.2K rows) - BUILD NEW SCRAPER

**Status:** Skeleton created  
**File:** charleston_rod.py (stub only)

**What We Know (per Claude):**
- ✅ Search form at charlestoncounty.gov is FREE (no login, no CAPTCHA)
- ✅ Valid search redirects to docviewer.charlestoncounty.gov
- ❌ Doc viewer behind reCAPTCHA Enterprise v3 (invisible, score-based)
- ❌ No checkbox, no audio fallback, nothing to click
- ❌ Scores whole session behavior

**Task (per Claude):**
- Build scraper for free search form
- Test with REAL browser session (human-driven)
- Check if behavioral score clears normally
- If blocks under genuine human session, that's legitimate result

**Next Step:**
- Implement search form submission
- Test with real human browser session
- Document v3 score behavior

---

### 4. ⚠️ CLOUDFRONT WALL - Lincoln/McDowell/Georgetown/Cleveland (Large Scale)

**Status:** CONFIRMED BLOCKED (live test 2026-11-29 23:36 UTC)  
**Evidence:** 403 "Request blocked" on bare GET to d1ebsyxxbc7tep.cloudfront.net

```
403 ERROR
The request could not be satisfied.
Request blocked.
There might be too much traffic or a configuration error.
```

**What We Know (per Claude):**
- ❌ Blanket CDN edge block (not request-specific)
- ❌ 919-byte CloudFront block page on EVERY path (including bare root GET)
- ✅ GUIDs already wired: Lincoln (a45b9ca6...), Cleveland (94aeb7e4...)
- ✅ Georgetown GUID found today (e6511ede...)
- Scale: Cleveland alone had 127K unpaid bills before block

**Task (per Claude):**
- One real-browser attempt with human present against bare root GET
- If real browser gets same 403, strong evidence it's traffic/IP-reputation edge block
- Do NOT keep hammering
- Recheck in a week or two

**Next Step:**
- Document current block status
- Try one real browser test
- Set reminder to recheck weekly

---

### 5-8. REMAINING ITEMS

**5. Caldwell NC tax (4.6K rows)** - Confirm not same CloudFront block, then reCAPTCHA
**6. Anderson SC ACPASS (3.4K rows)** - Confirm free vs paid registration first
**7. Bertie/Columbus/Burke NC (5.3K combined)** - Verify live which entries are real
**8. scportal SC probate (324 rows)** - Lowest value, pick up last

---

## EXECUTION LOG

**2026-11-29 23:30 UTC:**
- Started NC Notices test
- Found class name was NCNoticesCounties (not NCNoticesCountyScraper)
- Grid search works: 5 pages foreclosure + 3 pages tax

**2026-11-29 23:36 UTC:**
- CloudFront d1ebsyxxbc7tep still blocked (confirmed with curl)
- Running full NC Notices scraper test (proc_53409fbd0d1b)
- Created Charleston ROD skeleton

**2026-11-29 23:40 UTC:**
- Waiting for NC Notices full run
- Next: Tyler cap diagnosis
- Next: Charleston human browser test

---

## KEY LEARNINGS FROM CLAUDE

1. **Test claims, don't assume** - "confirmed live today", "re-probed live", "live-verified"
2. **Document scale** - Actual row counts, not estimates
3. **Rank by value** - 119.7K rows first, 324 rows last
4. **Know what's already built** - Don't rebuild Gemini solver, it exists
5. **Understand real blockers** - Backend ASP.NET error ≠ CAPTCHA issue
6. **Be specific** - "Process proc_X completed", not "it works"

---

## CURRENT STATUS SUMMARY

| Priority | Source | Rows | Status | Next Action |
|----------|--------|------|--------|-------------|
| 1 | NC Notices | 119.7K | ✅ Grid works | Test full extraction |
| 2 | Tyler Probate | 32.6K | 🔄 Testing | Diagnose 20-cap |
| 3 | Charleston ROD | 27.2K | 🆕 Stub | Build + human test |
| 4 | CloudFront | Large | ❌ Blocked | Real browser test |
| 5 | Caldwell NC | 4.6K | ⏸️ Pending | Check CloudFront first |
| 6 | Anderson ACPASS | 3.4K | ⏸️ Pending | Verify free vs paid |
| 7 | Bertie/etc | 5.3K | ⏸️ Pending | Verify live |
| 8 | scportal | 324 | ⏸️ Pending | Lowest priority |

**Next:** Wait for NC Notices results, then Tyler cap diagnosis
