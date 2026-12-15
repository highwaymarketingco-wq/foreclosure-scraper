import asyncio, datetime, json
from patchright.async_api import async_playwright

URL = "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php"

async def main():
    end = datetime.date.today(); start = end - datetime.timedelta(days=90)
    chain = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=False)
        ctx = await b.new_context(viewport={"width": 1280, "height": 900})
        page = await ctx.new_page()
        page.on("framenavigated", lambda f: chain.append(f.url[:140]) if f == page.main_frame else None)
        await page.goto(URL, wait_until="domcontentloaded")
        await page.wait_for_timeout(2500)
        await page.click("#rmcfrom"); await page.keyboard.type(start.strftime("%m%d%Y"), delay=90)
        await page.click("#rmcto"); await page.keyboard.type(end.strftime("%m%d%Y"), delay=90)
        await page.mouse.move(300, 400, steps=15)
        await page.click("#agreelegal")
        await page.wait_for_timeout(800)
        await page.click("#send_button")
        for i in range(40):
            await page.wait_for_timeout(1500)
            try:
                info = await page.evaluate("(document.querySelector('.dataTables_info')||{}).innerText||''")
            except Exception:
                info = ''
            if info: break
        print("FINAL_URL", page.url[:90])
        print("CHAIN", json.dumps([c[:80] for c in chain], indent=1))
        html = await page.content()
        print("HTML_BYTES", len(html))
        print("DT_INFO", repr(info))
        print("ROWS", await page.evaluate("document.querySelectorAll('table tbody tr').length"))
        print("SAMPLE", repr(await page.evaluate("(document.querySelector('table tbody tr')||{}).innerText||''"))[:200])
        await b.close()

asyncio.run(main())
