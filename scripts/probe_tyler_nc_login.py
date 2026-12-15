#!/usr/bin/env python
"""Probe: does a logged-in Tyler IdP session skip the AWS WAF image-grid on portal-nc Smart Search?

Prints only facts (URLs, titles, byte counts, markers). Run on the VM with DISPLAY=:99.
"""
import asyncio
import sys
from pathlib import Path

from patchright.async_api import async_playwright

sys.path.insert(0, "src")
from foreclosure_scraper.enrichment_waf_oss import solve_waf_via_browser  # noqa: E402

LOGIN = "https://odysseyidentityprovider.tylerhost.net/idp/account/signin"
SS = "https://portal-nc.tylertech.cloud/Portal/Home/Dashboard/29"
USER = "cashrandolphhigh@gmail.com"


async def main():
    pw_ = Path(".secrets/tyler_nc_credentials.txt").read_text().strip()
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1400, "height": 900})
        page = await ctx.new_page()
        await page.goto(SS, timeout=60000)
        await asyncio.sleep(4)
        await page.mouse.move(300, 300, steps=25)
        await page.mouse.move(700, 330, steps=40)
        print("waf solved:", await solve_waf_via_browser(page))
        await asyncio.sleep(4)
        html = await page.content()
        print("step1 url", page.url, "bytes", len(html), "waf" , "awswaf" in html.lower() or "human" in html.lower())
        print("step1 inputs", await page.eval_on_selector_all("input", "e=>e.map(x=>x.name+':'+x.type)"))
        await page.goto(LOGIN, timeout=60000)
        await asyncio.sleep(3)
        if "human" in (await page.content()).lower():
            print("login waf solved:", await solve_waf_via_browser(page))
            await asyncio.sleep(3)
        print("login url", page.url, "inputs", await page.eval_on_selector_all("input", "e=>e.map(x=>x.name+':'+x.type)"))
        await page.screenshot(path="/tmp/login1.png")
        await page.fill("input[type='text'],input[type='email']", USER)
        await page.fill("input[type='password']", pw_)
        await page.click("button[type='submit'],input[type='submit']")
        await asyncio.sleep(6)
        print("after login url", page.url)
        txt = (await page.inner_text("body"))[:300].replace("\n", " | ")
        print("after login body", txt)
        await page.screenshot(path="/tmp/login2.png")
        await page.goto(SS, timeout=60000)
        await asyncio.sleep(6)
        html = await page.content()
        print("smart search url", page.url, "bytes", len(html), "caseCriteria", "caseCriteria" in html,
              "waf", "awswaf" in html.lower() or "confirm you are human" in html.lower())
        await page.screenshot(path="/tmp/ss.png")
        await b.close()


asyncio.run(main())
