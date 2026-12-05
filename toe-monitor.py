import os
import json
import hashlib
import asyncio
from datetime import datetime, timedelta
import pytz
import requests
from playwright.async_api import async_playwright

# ================= НАЛАШТУВАННЯ КОРИСТУВАЧА =================
# Отримуються зі змінних середовища (безпечно для GitHub) або вписуються сюди
BOT_TOKEN = os.getenv("BOT_TOKEN", "ТВІЙ_ТОКЕН_БОТА")
CHAT_ID = os.getenv("CHAT_ID", "ТВІЙ_CHAT_ID")

# Твоя група (обов'язково)
MY_GROUP = os.getenv("MY_GROUP", "5.2")

# Детальна адреса (необов'язково, якщо заповниш - перевірятиме також ремонти за адресою)
# Приклад: "м. Тернопіль", "вул. Руська", "15" або "с. Великі Гаї", "вул. Галицька", "10"
CITY = os.getenv("MY_CITY", "")
STREET = os.getenv("MY_STREET", "")
HOUSE = os.getenv("MY_HOUSE", "")

STATE_FILE = "state.json"
TZ = pytz.timezone("Europe/Kyiv")
URL = "https://poweron.toe.com.ua/"
# ============================================================


def send_telegram(text: str):
    if not BOT_TOKEN or "ТВІЙ" in BOT_TOKEN:
        print("Не вказано BOT_TOKEN! Повідомлення:", text)
        return
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        requests.post(api_url, json=payload, timeout=15)
    except Exception as e:
        print(f"Помилка відправки в Telegram: {e}")


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "today_date": "",
        "today_schedule": "",
        "tomorrow_date": "",
        "tomorrow_schedule": "",
        "address_status": "",
        "reminded_slots": []
    }


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


async def fetch_toe_data():
    """Відкриває poweron.toe.com.ua, збирає графіки для групи та перевіряє адресу."""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(locale="uk-UA")
        page = await context.new_page()

        print(f"Відкриваю {URL}...")
        await page.goto(URL, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(3000)  # Чекаємо рендеру таблиць

        # 1. Якщо вказана детальна адреса — пробуємо ввести її у форму пошуку на сайті
        address_info = ""
        if CITY and STREET:
            try:
                inputs = await page.query_selector_all("input[type='text']")
                if len(inputs) >= 3:
                    await inputs[0].fill(CITY)
                    await page.wait_for_timeout(1000)
                    await page.keyboard.press("ArrowDown")
                    await page.keyboard.press("Enter")

                    await inputs[1].fill(STREET)
                    await page.wait_for_timeout(1000)
                    await page.keyboard.press("ArrowDown")
                    await page.keyboard.press("Enter")

                    if HOUSE:
                        await inputs[2].fill(HOUSE)
                        await page.wait_for_timeout(1000)
                        await page.keyboard.press("ArrowDown")
                        await page.keyboard.press("Enter")

                    # Шукаємо кнопку "Пошук" / "Перевірити"
                    btn = await page.query_selector("button:has-text('Пошук'), button:has-text('Знайти'), button[type='submit']")
                    if btn:
                        await btn.click()
                        await page.wait_for_timeout(2500)
                        body_text = await page.inner_text("body")
                        for line in body_text.splitlines():
                            if any(w in line.lower() for w in ["черг", "відключен", "ремонт", "аварійн", MY_GROUP]):
                                address_info += line.strip() + "\n"
            except Exception as e:
                print(f"Помилка при пошуку адреси: {e}")

        # 2. Збір тексту сторінки та витяг графіків для MY_GROUP
        full_text = await page.inner_text("body")
        await browser.close()

        return full_text, address_info.strip()


def parse_group_schedule(raw_text: str, group: str) -> dict:
    """
    Витягує інформацію по конкретній групі (наприклад, 5.2) на сьогодні та завтра.
    """
    now = datetime.now(TZ)
    today_str = now.strftime("%d.%m.%Y")
    tomorrow_str = (now + timedelta(days=1)).strftime("%d.%m.%Y")

    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    
    today_slots = []
    tomorrow_slots = []
    current_day = "today"

    for i, line in enumerate(lines):
        if tomorrow_str in line or "завтра" in line.lower():
            current_day = "tomorrow"
        elif today_str in line or "сьогодні" in line.lower():
            current_day = "today"

        # Шукаємо рядки, де згадується наша група (напр. 5.2 або 5.2 черга)
        if group in line:
            # Беремо сам рядок і сусідні, де зазвичай вказані години (напр. 08:00-11:00)
            context_chunk = " | ".join(lines[max(0, i):min(len(lines), i + 4)])
            if current_day == "tomorrow":
                tomorrow_slots.append(context_chunk)
            else:
                today_slots.append(context_chunk)

    return {
        "today_date": today_str,
        "today_text": "\n".join(dict.fromkeys(today_slots)),
        "tomorrow_date": tomorrow_str,
        "tomorrow_text": "\n".join(dict.fromkeys(tomorrow_slots))
    }


def check_upcoming_outage(today_text: str, state: dict, now: datetime):
    """Перевіряє, чи не починається відключення через 10-20 хвилин."""
    import re
    # Шукаємо всі інтервали виду 14:00-17:00 або 14:00 - 17:00
    intervals = re.findall(r"(\d{2}:\d{2})\s*[-–—]\s*(\d{2}:\d{2})", today_text)
    today_key = now.strftime("%Y-%m-%d")

    for start_str, end_str in intervals:
        hour, minute = map(int, start_str.split(":"))
        outage_start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff_minutes = (outage_start - now).total_seconds() / 60

        slot_id = f"{today_key}_{start_str}"
        # Якщо до відключення залишилось від 5 до 20 хвилин і ми ще не попереджали
        if 5 <= diff_minutes <= 20 and slot_id not in state["reminded_slots"]:
            send_telegram(
                f"⏳ <b>Нагадування (Група {MY_GROUP})!</b>\n"
                f"Через ~{int(diff_minutes)} хв (о <b>{start_str}</b>) очікується планове відключення світла до <b>{end_str}</b>.\n"
                f"🔌 Перевір заряд павербанків та телефону!"
            )
            state["reminded_slots"].append(slot_id)


async def main():
    state = load_state()
    now = datetime.now(TZ)

    raw_text, address_info = await fetch_toe_data()
    parsed = parse_group_schedule(raw_text, MY_GROUP)

    # 1. Перевірка змін на СЬОГОДНІ (тільки для нашої групи!)
    today_schedule = parsed["today_text"]
    if today_schedule:
        if state["today_date"] != parsed["today_date"]:
            # Новий день
            state["today_date"] = parsed["today_date"]
            state["today_schedule"] = today_schedule
            state["reminded_slots"] = []
            send_telegram(
                f"☀️ <b>Графік на сьогодні ({parsed['today_date']}) для групи {MY_GROUP}:</b>\n\n"
                f"<code>{today_schedule}</code>"
            )
        elif state["today_schedule"] != today_schedule:
            # Графік змінився саме для нашої групи!
            old_sched = state["today_schedule"]
            state["today_schedule"] = today_schedule
            send_telegram(
                f"⚠️ <b>УВАГА! Зміни в графіку на сьогодні ({parsed['today_date']}) для групи {MY_GROUP}!</b>\n\n"
                f"<b>Новий графік:</b>\n<code>{today_schedule}</code>\n\n"
                f"<i>Попередній варіант:</i>\n<code>{old_sched}</code>"
            )

    # 2. Поява або зміна графіка на ЗАВТРА (тільки для нашої групи!)
    tomorrow_schedule = parsed["tomorrow_text"]
    if tomorrow_schedule:
        if state["tomorrow_date"] != parsed["tomorrow_date"] or not state["tomorrow_schedule"]:
            state["tomorrow_date"] = parsed["tomorrow_date"]
            state["tomorrow_schedule"] = tomorrow_schedule
            send_telegram(
                f"📅 <b>З'явився графік на ЗАВТРА ({parsed['tomorrow_date']}) для групи {MY_GROUP}:</b>\n\n"
                f"<code>{tomorrow_schedule}</code>"
            )
        elif state["tomorrow_schedule"] != tomorrow_schedule:
            old_tom = state["tomorrow_schedule"]
            state["tomorrow_schedule"] = tomorrow_schedule
            send_telegram(
                f"🔄 <b>Оновлено графік на ЗАВТРА ({parsed['tomorrow_date']}) для групи {MY_GROUP}:</b>\n\n"
                f"<b>Новий:</b>\n<code>{tomorrow_schedule}</code>\n\n"
                f"<i>Було:</i>\n<code>{old_tom}</code>"
            )

    # 3. Перевірка адреси (аварійні/планові ремонти)
    if address_info and address_info != state.get("address_status", ""):
        state["address_status"] = address_info
        send_telegram(
            f"🏠 <b>Оновлення по твоїй адресі ({CITY}, {STREET} {HOUSE}):</b>\n\n"
            f"{address_info}"
        )

    # 4. Нагадування за 15 хв до вимкнення
    if today_schedule:
        check_upcoming_outage(today_schedule, state, now)

    save_state(state)


if __name__ == "__main__":
    asyncio.run(main())
