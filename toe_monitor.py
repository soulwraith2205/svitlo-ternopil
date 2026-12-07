import os
import json
import asyncio
from datetime import datetime, timedelta
import pytz
import requests
from playwright.async_api import async_playwright

# ================= НАЛАШТУВАННЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
MY_GROUP = os.getenv("MY_GROUP", "5.2").strip()

CITY = os.getenv("MY_CITY", "").strip()
STREET = os.getenv("MY_STREET", "").strip()
HOUSE = os.getenv("MY_HOUSE", "").strip()

STATE_FILE = "state.json"
TZ = pytz.timezone("Europe/Kyiv")
URL = "https://poweron.toe.com.ua/"
# ================================================


def send_telegram(text: str):
    if not BOT_TOKEN or not CHAT_ID:
        print("Не вказано BOT_TOKEN або CHAT_ID!")
        return
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        r = requests.post(api_url, json=payload, timeout=15)
        if not r.ok:
            print("Telegram API error:", r.text)
        else:
            print("Повідомлення успішно відправлено в Telegram!")
    except Exception as e:
        print(f"Помилка відправки в Telegram: {e}")


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "today_date": "",
        "today_schedule": "",
        "tomorrow_date": "",
        "tomorrow_schedule": "",
        "reminded_slots": []
    }


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


async def fill_select_by_index(page, index: int, value: str, field_name: str):
    inputs = page.locator("input[id^='react-select-']")
    inp = inputs.nth(index)

    await page.wait_for_function(
        f"""() => {{
            const els = document.querySelectorAll("input[id^='react-select-']");
            return els[{index}] && !els[{index}].disabled;
        }}""",
        timeout=15000
    )

    control = inp.locator("xpath=ancestor::div[contains(@class, 'control')][1]")
    if await control.count() > 0:
        await control.click()
    else:
        await inp.focus()

    await inp.fill(value)
    await page.wait_for_timeout(1500)

    option = page.locator("div[id*='-option-']").first
    await option.wait_for(state="visible", timeout=10000)
    option_text = await option.inner_text()
    await option.click()
    await page.wait_for_timeout(1000)
    print(f"Заповнено {field_name}: вибрано '{option_text.strip()}'")


async def fetch_schedules_via_browser() -> dict:
    """Відкриває сайт у браузері, вводить адресу та перехоплює JSON від API a_gpv_g."""
    schedules_by_date = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        context = await browser.new_context(locale="uk-UA")
        page = await context.new_page()

        async def handle_response(resp):
            try:
                if "a_gpv_g" in resp.url and resp.status == 200:
                    data = await resp.json()
                    for member in data.get("hydra:member", []):
                        raw_date = member.get("dateGraph", "")[:10]
                        if not raw_date:
                            continue
                        date_formatted = datetime.strptime(raw_date, "%Y-%m-%d").strftime("%d.%m.%Y")
                        data_json = member.get("dataJson", {})
                        group_key = MY_GROUP if MY_GROUP in data_json else (next(iter(data_json.keys()), None))
                        if group_key and "times" in data_json[group_key]:
                            schedules_by_date[date_formatted] = {
                                "group": group_key,
                                "times": data_json[group_key]["times"]
                            }
            except Exception as e:
                print(f"Помилка обробки API відповіді: {e}")

        page.on("response", handle_response)

        print(f"Відкриваю {URL}...")
        await page.goto(URL, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2000)

        await fill_select_by_index(page, 0, CITY, "Населений пункт")
        await fill_select_by_index(page, 1, STREET, "Вулиця")
        await fill_select_by_index(page, 2, HOUSE, "Будинок")

        print("Натискаю 'Знайти' і чекаю відповідь API...")
        try:
            async with page.expect_response(
                lambda r: "a_gpv_g" in r.url and r.status == 200,
                timeout=20000
            ) as resp_info:
                await page.locator("button:has-text('Знайти')").first.click()
            await resp_info.value
            await page.wait_for_timeout(500)
        except Exception as e:
            print(f"Помилка очікування відповіді API: {e}")

        await browser.close()

    return schedules_by_date


def format_times_dict(times: dict) -> tuple[str, list]:
    """
    Перетворює словник {"00:00": "0", ..., "12:00": "10", "12:30": "1"}
    у зрозумілі інтервали:
    - "1" -> гарантоване вимкнення
    - "10" -> перемикання (30 хв)
    - "0" -> світло є
    """
    sorted_keys = sorted(times.keys())
    if not sorted_keys:
        return "Дані по годинах відсутні.", []

    def add_30_min(t_str: str) -> str:
        h, m = map(int, t_str.split(":"))
        total = h * 60 + m + 30
        if total >= 1440:
            return "23:59"
        return f"{total // 60:02d}:{total % 60:02d}"

    blocks = []
    cur_start = None
    cur_end = None
    strict_start = None
    strict_end = None

    for t_str in sorted_keys:
        code = str(times[t_str])
        end_t = add_30_min(t_str)

        if code in ("1", "10"):
            if cur_start is None:
                cur_start = t_str
            cur_end = end_t

            if code == "1":
                if strict_start is None:
                    strict_start = t_str
                strict_end = end_t
        else:
            if cur_start is not None:
                blocks.append((cur_start, cur_end, strict_start, strict_end))
                cur_start = cur_end = strict_start = strict_end = None

    if cur_start is not None:
        blocks.append((cur_start, cur_end, strict_start, strict_end))

    if not blocks:
        return "🟢 <b>Відключень не заплановано!</b> Світло має бути весь день.", []

    lines = []
    alert_intervals = []
    for c_start, c_end, s_start, s_end in blocks:
        full_range = f"{c_start} – {c_end}"
        alert_intervals.append((c_start, c_end))
        if s_start and (s_start != c_start or s_end != c_end):
            lines.append(
                f"🔴 <b>{s_start} – {s_end}</b> — вимкнення світла\n"
                f"\u00A0\u00A0\u00A0\u00A0\u00A0\u00A0<i>(з урахуванням перемикань: {full_range})</i>"
            )
        else:
            lines.append(f"🔴 <b>{full_range}</b> — вимкнення світла")

    return "\n".join(lines), alert_intervals


def check_upcoming_outage(intervals: list, group: str, state: dict, now: datetime):
    today_key = now.strftime("%Y-%m-%d")
    for start_str, end_str in intervals:
        hour, minute = map(int, start_str.split(":"))
        outage_start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff_minutes = (outage_start - now).total_seconds() / 60

        slot_id = f"{today_key}_{start_str}"
        if 2 <= diff_minutes <= 20 and slot_id not in state["reminded_slots"]:
            send_telegram(
                f"⏳ <b>Нагадування (Черга {group})!</b>\n"
                f"Через ~{int(diff_minutes)} хв (о <b>{start_str}</b>) починається перемикання/вимкнення світла (до <b>{end_str}</b>).\n"
                f"🔌 Встигни поставити на зарядку павербанки!"
            )
            state["reminded_slots"].append(slot_id)


async def main():
    state = load_state()
    now = datetime.now(TZ)
    today_str = now.strftime("%d.%m.%Y")
    tomorrow_str = (now + timedelta(days=1)).strftime("%d.%m.%Y")

    schedules = await fetch_schedules_via_browser()
    print("Знайдені дати в API:", list(schedules.keys()))

    # 1. Графік на СЬОГОДНІ
    if today_str in schedules:
        group = schedules[today_str]["group"]
        formatted_today, today_intervals = format_times_dict(schedules[today_str]["times"])

        if state["today_date"] != today_str or state["today_schedule"] != formatted_today:
            old_sched = state["today_schedule"]
            is_update = (state["today_date"] == today_str and old_sched and "Не вдалося" not in old_sched)
            state["today_date"] = today_str
            state["today_schedule"] = formatted_today

            if not is_update:
                state["reminded_slots"] = []
                send_telegram(
                    f"☀️ <b>Графік на сьогодні ({today_str}) | Черга {group}:</b>\n\n"
                    f"{formatted_today}"
                )
            else:
                send_telegram(
                    f"⚠️ <b>УВАГА! Зміни в графіку на сьогодні ({today_str}) для Черги {group}!</b>\n\n"
                    f"<b>Новий графік:</b>\n{formatted_today}\n\n"
                    f"<i>Попередній варіант:</i>\n{old_sched}"
                )

        check_upcoming_outage(today_intervals, group, state, now)

    # 2. Графік на ЗАВТРА
    if tomorrow_str in schedules:
        group = schedules[tomorrow_str]["group"]
        formatted_tomorrow, _ = format_times_dict(schedules[tomorrow_str]["times"])

        if state["tomorrow_date"] != tomorrow_str or not state["tomorrow_schedule"]:
            state["tomorrow_date"] = tomorrow_str
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"📅 <b>З'явився графік на ЗАВТРА ({tomorrow_str}) | Черга {group}:</b>\n\n"
                f"{formatted_tomorrow}"
            )
        elif state["tomorrow_schedule"] != formatted_tomorrow:
            old_tom = state["tomorrow_schedule"]
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"🔄 <b>Оновлено графік на ЗАВТРА ({tomorrow_str}) для Черги {group}!</b>\n\n"
                f"<b>Новий:</b>\n{formatted_tomorrow}\n\n"
                f"<i>Було:</i>\n{old_tom}"
            )

    save_state(state)


if __name__ == "__main__":
    asyncio.run(main())
