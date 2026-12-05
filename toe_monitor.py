import os
import json
import asyncio
import requests
from playwright.async_api import async_playwright

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
CITY = os.getenv("MY_CITY", "").strip()
STREET = os.getenv("MY_STREET", "").strip()
HOUSE = os.getenv("MY_HOUSE", "").strip()
URL = "https://poweron.toe.com.ua/"


def send_telegram(text: str):
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    requests.post(api_url, json={
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML"
    }, timeout=15)


async def fill_select_by_index(page, index: int, value: str):
    inputs = page.locator("input[id^='react-select-']")
    inp = inputs.nth(index)
    await page.wait_for_function(
        f"() => {{ const els = document.querySelectorAll(\"input[id^='react-select-']\"); return els[{index}] && !els[{index}].disabled; }}",
        timeout=15000
    )
    control = inp.locator("xpath=ancestor::div[contains(@class, 'control')][1]")
    await control.click()
    await inp.fill(value)
    await page.wait_for_timeout(1500)
    option = page.locator("div[id*='-option-']").first
    await option.wait_for(state="visible", timeout=10000)
    await option.click()
    await page.wait_for_timeout(1000)


async def main():
    captured_json = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(locale="uk-UA", viewport={"width": 1366, "height": 1400})

        async def on_response(resp):
            try:
                if resp.status == 200 and "json" in resp.headers.get("content-type", ""):
                    url_l = resp.url.lower()
                    if not any(x in url_l for x in ["city", "street", "house", "settlement", "vul"]):
                        body = await resp.text()
                        captured_json.append(f"URL: {resp.url}\nBODY: {body[:1200]}")
            except Exception:
                pass

        page.on("response", on_response)

        await page.goto(URL, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2000)

        await fill_select_by_index(page, 0, CITY)
        await fill_select_by_index(page, 1, STREET)
        await fill_select_by_index(page, 2, HOUSE)

        await page.locator("button:has-text('Знайти')").first.click()
        await page.wait_for_timeout(4500)

        # Беремо HTML навколо тексту "12:00"
        cell_html = await page.evaluate("""() => {
            const el = Array.from(document.querySelectorAll('*')).find(e => (e.innerText || '').trim() === '12:00');
            if (!el) return 'Елемент 12:00 не знайдено';
            return el.parentElement?.parentElement?.outerHTML || el.parentElement?.outerHTML || el.outerHTML;
        }""")

        await browser.close()

    msg = f"<b>HTML клітинки 12:00:</b>\n<code>{cell_html[:1500].replace('<', '&lt;').replace('>', '&gt;')}</code>\n\n"
    if captured_json:
        msg += f"<b>API відповідь:</b>\n<code>{captured_json[-1][:1800].replace('<', '&lt;').replace('>', '&gt;')}</code>"
    else:
        msg += "<b>API відповідь:</b> порожньо"

    send_telegram(msg[:4000])


if __name__ == "__main__":
    asyncio.run(main())
