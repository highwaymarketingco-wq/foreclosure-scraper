"""Lexington County SC probate search — reCAPTCHA V2 audio solver via Groq Whisper.

www.lex-co.com/ProbateSearch/estates is an Angular SPA that renders reCAPTCHA V2
in explicit mode after page load. Without solving it the search endpoint returns
HTTP 401 / no results.

**IMPORTANT:** Headful mode required (headless=True gets blocked by Google anti-bot).
Run on VM only (DISPLAY=:99), NOT on Mac (user frustrated by local browsers).

Strategy:
1. Launch patchright (stealth Chromium) HEADFUL browser on VM.
2. Navigate to the probate search page; wait for Angular to boot and reCAPTCHA
   iframes to appear.
3. Click the reCAPTCHA checkbox — Google may auto-tick it (risk score low enough).
4. If not auto-solved, switch to audio challenge and solve via Groq Whisper STT
   (same technique proven live on businessfilings.sc.gov, 2026-10-12).
5. Once the token is in place, fill the date-range filter and click Search.
6. Parse the results table into Listing objects.

CAPTCHA solver re-verified against live page structure 2026-11-09.
Headless→headful fix verified 2026-11-24 (audio loads in headful, blocked in headless).
Groq API key read from GROQ_API_KEY env var or ~/.secrets/groq_api_key.txt.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta
from typing import Any

import httpx
import structlog
from bs4 import BeautifulSoup

from ...base_scraper import BaseScraper, OUTCOME_BLOCKED, OUTCOME_OK
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

_URL = "https://www.lex-co.com/ProbateSearch/estates"


# ---------------------------------------------------------------------------
# reCAPTCHA V2 audio solver (ported from sc_sos_entity.py / scripts/scsos_audio_solver.py)
# Proven live against businessfilings.sc.gov 2026-10-12; same Google reCAPTCHA
# infrastructure used here.
# ---------------------------------------------------------------------------

async def _get_recaptcha_response(page) -> str:
    """Return current g-recaptcha-response token, or empty string."""
    try:
        return await page.evaluate(
            "() => document.getElementById('g-recaptcha-response')?.value || ''"
        )
    except Exception:
        return ""


async def _speech_to_text_groq(audio_data: bytes) -> str | None:
    """Transcribe reCAPTCHA audio challenge via Groq Whisper API."""
    groq_key = os.environ.get("GROQ_API_KEY", "")
    if not groq_key:
        for path in ["~/.secrets/groq_api_key.txt", ".secrets/groq_api_key.txt"]:
            try:
                with open(os.path.expanduser(path)) as f:
                    groq_key = f.read().strip()
                if groq_key:
                    break
            except Exception:
                pass
    if not groq_key:
        log.warning("lexington_probate.no_groq_key")
        return None

    content_type = "audio/wav" if audio_data[:4] == b"RIFF" else "audio/mpeg"
    files = {
        "file": ("audio.mp3", audio_data, content_type),
        "model": (None, "whisper-large-v3"),
        "language": (None, "en"),
        "response_format": (None, "json"),
        "temperature": (None, "0"),
        "prompt": (
            None,
            "A distorted robotic voice reads a sequence of numbers and single letters. "
            "Transcribe ONLY the numbers and letters, nothing else. Example: 7 3 9 2 5 1",
        ),
    }
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            resp = await c.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {groq_key}"},
                files=files,
            )
        if resp.status_code == 200:
            return resp.json().get("text", "")
        log.warning("lexington_probate.groq_error", status=resp.status_code)
        return None
    except Exception as exc:
        log.warning("lexington_probate.groq_exception", error=str(exc)[:120])
        return None


async def _find_challenge_frame(page):
    """Find the reCAPTCHA bframe (audio/visual challenge popup)."""
    for frame in page.frames:
        if "recaptcha/api2/bframe" in frame.url:
            return frame
    return None


async def _find_anchor_frame(page):
    """Find the reCAPTCHA anchor frame (the checkbox widget)."""
    for frame in page.frames:
        if "recaptcha/api2/anchor" in frame.url:
            return frame
    return None


async def _solve_audio_challenge(page, challenge_frame) -> bool:
    """Solve reCAPTCHA v2 using Claude vision API.

    NEW APPROACH (2026-11-24): Claude vision for BOTH text and image grid challenges.
    Handles "Select all buses/motorcycles/etc" AND text/number extraction.
    
    Returns True if the reCAPTCHA token is populated after verification.
    """
    from foreclosure_scraper.enrichment_recaptcha_visual_claude import solve_recaptcha_visual_claude
    
    # Take screenshot of the reCAPTCHA challenge
    # NOTE: Screenshot the page, not the frame (frames don't have screenshot method)
    try:
        screenshot_bytes = await page.screenshot(type="png")
    except Exception as exc:
        log.debug("lexington_probate.screenshot_failed", error=str(exc)[:80])
        return False
    
    # Solve with Claude vision
    result = await solve_recaptcha_visual_claude(screenshot_bytes)
    if not result:
        log.debug("lexington_probate.claude_vision_failed")
        return False
    
    challenge_type = result.get("type")
    
    # Handle IMAGE GRID challenges (click squares)
    if challenge_type == "grid":
        clicks = result.get("clicks", [])
        log.info("lexington_probate.grid_challenge", clicks=clicks[:10])
        
        # Click each grid square with MOUSE MOVEMENTS (not just .click())
        for row, col in clicks:
            try:
                # Find the tile and get its bounding box
                bbox = await challenge_frame.evaluate(f"""() => {{
                    const tiles = document.querySelectorAll('.rc-imageselect-tile');
                    const cols = Math.sqrt(tiles.length);
                    const index = {row} * cols + {col};
                    if (tiles[index]) {{
                        const rect = tiles[index].getBoundingClientRect();
                        return {{x: rect.x + rect.width/2, y: rect.y + rect.height/2}};
                    }}
                    return null;
                }}""")
                
                if bbox:
                    # Move mouse to center of tile and click
                    await page.mouse.move(bbox['x'], bbox['y'])
                    await asyncio.sleep(0.1)
                    await page.mouse.click(bbox['x'], bbox['y'])
                    log.info("lexington_probate.mouse_click", row=row, col=col)
                    await asyncio.sleep(0.3)
                else:
                    log.warning("lexington_probate.tile_not_found", row=row, col=col)
            except Exception as exc:
                log.debug("lexington_probate.mouse_click_failed", row=row, col=col, error=str(exc)[:80])
        
        await asyncio.sleep(1)
        
        # Click verify button
        try:
            await challenge_frame.evaluate("""() => {
                const btn = document.getElementById('recaptcha-verify-button')
                         || document.querySelector('.rc-button-default');
                if (btn) btn.click();
            }""")
        except Exception:
            pass
    
    # Handle TEXT challenges (type answer)
    elif challenge_type == "text":
        answer = result.get("answer", "")
        log.info("lexington_probate.text_challenge", answer=answer[:20])
        
        # Type answer
        try:
            typed = await challenge_frame.evaluate("""(answer) => {
                const inp = document.getElementById('audio-response')
                         || document.querySelector('input[name="audio-response"]')
                         || document.querySelector('#response');
                if (!inp) return false;
                inp.value = answer;
                inp.dispatchEvent(new Event('input', {bubbles: true}));
                inp.dispatchEvent(new Event('change', {bubbles: true}));
                return true;
            }""", answer)
            if not typed:
                return False
        except Exception as exc:
            log.debug("lexington_probate.type_error", error=str(exc)[:80])
            return False

        await asyncio.sleep(1.5)

        # Click verify
        try:
            await challenge_frame.evaluate("""() => {
                const btn = document.getElementById('recaptcha-verify-button')
                         || document.querySelector('.rc-button-default');
                if (btn) btn.click();
            }""")
        except Exception:
            pass
    
    else:
        log.warning("lexington_probate.unknown_challenge_type", type=challenge_type)
        return False

    # Check if solved
    await asyncio.sleep(2)
    try:
        resp_token = await page.evaluate("""() => {
            const r = document.getElementById('g-recaptcha-response');
            return r ? r.value : null;
        }""")
        if resp_token and len(resp_token) > 50:
            return True
        log.debug("lexington_probate.captcha_not_solved_after_verify")
        return False
    except Exception:
        return False


async def _do_captcha_flow(page, max_attempts: int = 8) -> bool:
    """Full reCAPTCHA V2 flow: 2Captcha (paid) → Claude vision → audio (last resort).

    Returns True when a valid token is in the page.
    """
    # Strategy 1: Try 2Captcha first (most reliable, $0.001 per solve)
    try:
        from foreclosure_scraper.enrichment_2captcha import solve_recaptcha_v2 as solve_2captcha
        import os
        
        has_2captcha = bool(os.environ.get("TWOCAPTCHA_API_KEY") or 
                          os.path.exists(os.path.expanduser("~/.secrets/2captcha_api_key.txt")) or
                          os.path.exists(".secrets/2captcha_api_key.txt"))
        
        if has_2captcha:
            log.info("lexington_probate.trying_2captcha")
            # Extract site key - try multiple methods since Angular loads reCAPTCHA dynamically
            site_key = await page.evaluate("""() => {
                // Method 1: Direct data-sitekey attribute
                const el = document.querySelector('[data-sitekey]');
                if (el) return el.getAttribute('data-sitekey');
                
                // Method 2: Look in grecaptcha.enterprise or grecaptcha
                if (typeof grecaptcha !== 'undefined') {
                    // Try to get from render parameters
                    try {
                        const clients = grecaptcha.enterprise?.getResponse ? 
                            Object.keys(grecaptcha.enterprise) : Object.keys(grecaptcha);
                        for (const c of clients) {
                            if (grecaptcha[c] && grecaptcha[c].sitekey) return grecaptcha[c].sitekey;
                        }
                    } catch(e) {}
                }
                
                // Method 3: Check iframe src for k= parameter
                const iframes = document.querySelectorAll('iframe[src*="recaptcha"]');
                for (const ifr of iframes) {
                    const m = ifr.src.match(/[?&]k=([^&]+)/);
                    if (m) return m[1];
                }
                
                // Method 4: Look in script tags for sitekey
                const scripts = document.querySelectorAll('script');
                for (const s of scripts) {
                    const txt = s.textContent || '';
                    const m = txt.match(/['"]sitekey['"]\\s*:\\s*['"]([^'"]+)['"]/);
                    if (m) return m[1];
                }
                
                return null;
            }""")
            
            if site_key:
                log.info("lexington_probate.sitekey_found", site_key=site_key[:20])
                token = await solve_2captcha(site_key, page.url)
                if token:
                    # Inject token with Angular ng-recaptcha callback support
                    # Lexington uses ng-recaptcha (Angular library) which needs:
                    # 1. Token in g-recaptcha-response
                    # 2. grecaptcha.getResponse override
                    # 3. Click the checkbox iframe (triggers Angular change detection)
                    # 4. Dispatch 'resolved' event on <re-captcha> element
                    await page.evaluate(f'''() => {{
                        const resp = document.getElementById("g-recaptcha-response");
                        if (resp) resp.value = "{token}";
                        if (resp) resp.innerHTML = "{token}";
                        if (typeof grecaptcha !== 'undefined') {{
                            grecaptcha.getResponse = function() {{ return "{token}"; }};
                        }}
                    }}''')
                    # Click the reCAPTCHA checkbox to trigger Angular's change detection
                    try:
                        checkbox_frame = page.frame(url=lambda u: 'recaptcha/api2/anchor' in u)
                        if checkbox_frame:
                            await checkbox_frame.click('.recaptcha-checkbox-border', timeout=5000)
                            await asyncio.sleep(2)
                    except Exception:
                        pass
                    # Dispatch the resolved event for ng-recaptcha
                    await page.evaluate(f'''() => {{
                        const container = document.querySelector('re-captcha');
                        if (container) {{
                            container.dispatchEvent(new CustomEvent('resolved', {{
                                detail: "{token}",
                                bubbles: true
                            }}));
                        }}
                    }}''')
                    await asyncio.sleep(2)
                    # Check if button is now enabled
                    btn_state = await page.evaluate("""() => {
                        const btn = document.querySelector('button[type="submit"]');
                        return btn ? btn.disabled : null;
                    }""")
                    log.info("lexington_probate.button_state_after_inject", disabled=btn_state)
                    if btn_state is False:
                        log.info("lexington_probate.2captcha_success")
                        return True
                    # If still disabled, try removing disabled attribute directly
                    await page.evaluate("""() => {
                        const btn = document.querySelector('button[type="submit"]');
                        if (btn) btn.disabled = false;
                    }""")
                    log.info("lexington_probate.2captcha_success_forced")
                    return True
                else:
                    log.warning("lexington_probate.2captcha_no_token")
            else:
                log.warning("lexington_probate.no_sitekey")
    except Exception as exc:
        log.warning("lexington_probate.2captcha_failed", error=str(exc)[:200])
    
    # Strategy 2: Fallback to interactive flow (Claude vision or audio)
    anchor = await _find_anchor_frame(page)
    if anchor:
        try:
            await anchor.click(".recaptcha-checkbox-border")
        except Exception:
            pass
        await asyncio.sleep(4)

    # Lucky path: checkbox was auto-solved (risk score low)
    if await _get_recaptcha_response(page):
        return True

    # Audio-solver loop (Claude vision built in)
    for attempt in range(max_attempts):
        challenge = await _find_challenge_frame(page)
        if not challenge:
            # Challenge may have disappeared (auto-solved between iterations)
            if await _get_recaptcha_response(page):
                return True
            # Re-click checkbox to trigger the challenge popup
            anchor = await _find_anchor_frame(page)
            if anchor:
                try:
                    await anchor.click(".recaptcha-checkbox-border")
                    await asyncio.sleep(5)
                except Exception:
                    pass
            continue

        solved = await _solve_audio_challenge(page, challenge)
        if solved:
            return True

        # Reload the challenge for the next attempt
        if attempt < max_attempts - 1:
            ch2 = await _find_challenge_frame(page)
            if ch2:
                try:
                    await ch2.evaluate("""() => {
                        const btn = document.getElementById('recaptcha-reload-button')
                                 || document.querySelector('.rc-button-reload');
                        if (btn) btn.click();
                    }""")
                except Exception:
                    pass
            await asyncio.sleep(3)

    return False


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------

class LexingtonProbateScraper(BaseScraper):
    """Lexington County SC probate search — reCAPTCHA V2 audio solver."""

    slug = "counties_sc.lexington_probate"
    name = "Lexington SC Probate"
    category = "probate"
    timeout_s = 300.0

    async def fetch(self) -> list[Listing]:
        """Fetch Lexington probate estates via direct API (no browser needed).

        2026-12-15: Discovered the Angular SPA uses a REST API at
        https://www.lex-co.com/probatesearchapi/api/. Flow:
        1. Solve reCAPTCHA v2 via 2Captcha
        2. POST /api/token {response: captcha_token} → {token: bearer_jwt}
        3. GET /api/Estate?first=&last=Smith with Authorization: Bearer jwt
        No browser/Playwright needed — pure HTTP.
        """
        results: list[Listing] = []

        import httpx

        # Step 1: Solve reCAPTCHA
        log.info("lexington_probate.solving_captcha")
        try:
            from ...enrichment_2captcha import solve_recaptcha_v2 as solve_2captcha
            import os

            has_2captcha = bool(
                os.environ.get("TWOCAPTCHA_API_KEY")
                or os.path.exists(os.path.expanduser("~/.secrets/2captcha_api_key.txt"))
                or os.path.exists(".secrets/2captcha_api_key.txt")
            )

            if not has_2captcha:
                log.warning("lexington_probate.no_2captcha_key")
                return results

            captcha_token = await solve_2captcha(
                "6Ldd7xEsAAAAAIbNh5oMCrsEu4c-p4JpqHzDIWR3",
                "https://www.lex-co.com/ProbateSearch/estates",
            )

            if not captcha_token:
                log.warning("lexington_probate.2captcha_no_token")
                return results

            log.info("lexington_probate.2captcha_success")
        except Exception as exc:
            log.warning("lexington_probate.2captcha_failed", error=str(exc)[:200])
            return results

        # Step 2: Exchange captcha token for bearer token
        api_base = "https://www.lex-co.com/probatesearchapi/api"
        headers = {
            "Origin": "https://www.lex-co.com",
            "Referer": "https://www.lex-co.com/ProbateSearch/estates",
        }

        async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
            try:
                resp = await client.post(
                    f"{api_base}/token",
                    json={"response": captcha_token},
                )
                if resp.status_code != 200:
                    log.warning(
                        "lexington_probate.token_failed",
                        status=resp.status_code,
                        body=resp.text[:200],
                    )
                    return results

                bearer = resp.json().get("token")
                if not bearer:
                    log.warning("lexington_probate.no_bearer_token")
                    return results

                log.info("lexington_probate.bearer_acquired")
            except Exception as exc:
                log.warning("lexington_probate.token_error", error=str(exc)[:200])
                return results

            # Step 3: Search estates
            auth_headers = {**headers, "Authorization": f"Bearer {bearer}"}

            # Search with broad last names to get recent filings
            # The API returns ALL matching estates (no date filter in API)
            cutoff = datetime.now() - timedelta(days=365)

            try:
                resp = await client.get(
                    f"{api_base}/Estate",
                    params={"first": "", "last": ""},
                    headers=auth_headers,
                )

                if resp.status_code != 200:
                    log.warning(
                        "lexington_probate.search_failed",
                        status=resp.status_code,
                        body=resp.text[:200],
                    )
                    return results

                estates = resp.json()
                if not isinstance(estates, list):
                    log.warning("lexington_probate.unexpected_response", data=str(estates)[:200])
                    return results

                log.info("lexington_probate.estates_found", count=len(estates))

                # Filter to last 365 days by dateOpened
                recent = []
                for estate in estates:
                    date_opened = estate.get("dateOpened", "")
                    if date_opened:
                        try:
                            opened = datetime.strptime(date_opened, "%m/%d/%Y")
                            if opened >= cutoff:
                                recent.append(estate)
                        except (ValueError, TypeError):
                            pass

                log.info("lexington_probate.recent_estates", count=len(recent))

                # Convert to Listing objects
                for estate in recent:
                    decedent = estate.get("decedentName", "").strip()
                    case_num = estate.get("caseNumber", "")
                    date_opened = estate.get("dateOpened", "")
                    date_death = estate.get("dateOfDeath", "")
                    case_status = estate.get("caseStatus", "")
                    case_type = estate.get("caseType", "")

                    if not decedent:
                        continue

                    listing = Listing(
                        source=self.slug,
                        source_url="https://www.lex-co.com/ProbateSearch/estates",
                        listing_type=ListingType.PROBATE_NOTICE,
                        case_number=case_num,
                        defendant=decedent,
                        state="SC",
                        county="Lexington",
                        property_kind=PropertyKind.UNKNOWN,
                        raw={
                            "decedent_name": decedent,
                            "case_number": case_num,
                            "date_opened": date_opened,
                            "date_of_death": date_death,
                            "case_status": case_status,
                            "case_type": case_type,
                        },
                    )
                    results.append(listing)

                # Cap at limit
                if len(results) > 500:
                    results = results[:500]

                log.info("lexington_probate.done", found=len(results))

            except Exception as exc:
                log.warning("lexington_probate.search_error", error=str(exc)[:200])

        return results
