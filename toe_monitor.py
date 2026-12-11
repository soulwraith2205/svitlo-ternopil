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

REMIND_BEFORE_MINUTES = 30  # За скільки хвилин до чорної зони нагадувати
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

    option = page.locator("div[id*='-option-']").first
    await option.wait_for(state="visible", timeout=10000)
    await option.click()
    print(f"Вибрано {field_name}")


async def fetch_schedules_via_browser() -> dict:
    schedules_by_date = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        context = await browser.new_context(locale="uk-UA")
        page = await context.new_page()

        # Блокуємо картинки, шрифти та стилі для швидшого завантаження
        await page.route(
            "**/*.{png,jpg,jpeg,gif,svg,webp,woff,woff2,ttf,css}",
            lambda route: route.abort()
        )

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

        await page.goto(URL, wait_until="domcontentloaded", timeout=45000)

        await fill_select_by_index(page, 0, CITY, "Населений пункт")
        await fill_select_by_index(page, 1, STREET, "Вулиця")
        await fill_select_by_index(page, 2, HOUSE, "Будинок")

        try:
            async with page.expect_response(
                lambda r: "a_gpv_g" in r.url and r.status == 200,
                timeout=20000
            ) as resp_info:
                await page.locator("button:has-text('Знайти')").first.click()
            await resp_info.value
            await page.wait_for_timeout(300)
        except Exception as e:
            print(f"Помилка очікування відповіді API: {e}")

        await browser.close()

    return schedules_by_date


def format_times_dict(times: dict) -> tuple[str, list]:
    """
    Повертає відформатований текст графіка та список тільки ЧОРНИХ ('1') інтервалів:
    [(strict_start, strict_end, full_start, full_end), ...]
    """
    sorted_keys = sorted(times.keys())
    if not sorted_keys:
        return "Дані відсутні.", []

    def add_30_min(t_str: str) -> str:
        h, m = map(int, t_str.split(":"))
        total = h * 60 + m + 30
        if total >= 1440:
            return "23:59"
        return f"{total // 60:02d}:{total % 60:02d}"

    blocks = []
    cur_start = cur_end = None
    strict_start = strict_end = None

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
        return "🟢 Відключень не заплановано.", []

    lines = []
    strict_intervals = []

    for c_start, c_end, s_start, s_end in blocks:
        full_range = f"{c_start} – {c_end}"
        if s_start and s_end:
            strict_intervals.append((s_start, s_end, c_start, c_end))
            if s_start != c_start or s_end != c_end:
                lines.append(f"🔴 <b>{s_start} – {s_end}</b> <i>(перемикання: {full_range})</i>")
            else:
                lines.append(f"🔴 <b>{s_start} – {s_end}</b>")
        else:
            # Якщо є тільки сіра зона без чорної
            lines.append(f"⚪ <b>{full_range}</b> <i>(можливе перемикання)</i>")

    return "\n".join(lines), strict_intervals


def check_reminders(strict_intervals: list, group: str, state: dict, now: datetime):
    today_key = now.strftime("%Y-%m-%d")
    # Очищаємо старі записи нагадувань за попередні дні
    state["reminded_slots"] = [s for s in state["reminded_slots"] if s.startswith(today_key)]

    for s_start, s_end, c_start, c_end in strict_intervals:
        # 1. Нагадування про ВИМКНЕННЯ (старт чорної зони)
        sh, sm = map(int, s_start.split(":"))
        outage_start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
        diff_off = (outage_start - now).total_seconds() / 60

        off_id = f"{today_key}_off_{s_start}"
        if 10 <= diff_off <= REMIND_BEFORE_MINUTES and off_id not in state["reminded_slots"]:
            mins = max(1, round(diff_off))
            extra = f"\n<i>Перемикання: {c_start} – {c_end}</i>" if (c_start != s_start or c_end != s_end) else ""
            send_telegram(
                f"🔴 <b>Вимкнення о {s_start}</b> (через ~{mins} хв) | Черга {group}"
                f"{extra}"
            )
            state["reminded_slots"].append(off_id)

        # 2. Нагадування про УВІМКНЕННЯ (кінець чорної зони, якщо не кінець доби 23:59)
        if s_end != "23:59":
            eh, em = map(int, s_end.split(":"))
            outage_end = now.replace(hour=eh, minute=em, second=0, microsecond=0)
            diff_on = (outage_end - now).total_seconds() / 60

            on_id = f"{today_key}_on_{s_end}"
            if 10 <= diff_on <= REMIND_BEFORE_MINUTES and on_id not in state["reminded_slots"]:
                mins = max(1, round(diff_on))
                extra = f"\n<i>Перемикання до {c_end}</i>" if c_end != s_end else ""
                send_telegram(
                    f"🟢 <b>Увімкнення о {s_end}</b> (через ~{mins} хв) | Черга {group}"
                    f"{extra}"
                )
                state["reminded_slots"].append(on_id)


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
        formatted_today, strict_intervals = format_times_dict(schedules[today_str]["times"])

        if state["today_date"] != today_str:
            # Перехід на нову добу (00:01)
            prev_tomorrow_date = state.get("tomorrow_date", "")
            prev_tomorrow_sched = state.get("tomorrow_schedule", "")

            state["today_date"] = today_str
            state["today_schedule"] = formatted_today
            state["reminded_slots"] = []

            # Надсилаємо тільки якщо цей графік ще не приходив як "на завтра" або він встиг змінитись
            if prev_tomorrow_date == today_str and prev_tomorrow_sched == formatted_today:
                print("Графік на сьогодні збігається з учорашнім прогнозом на завтра — пропускаємо дубль.")
            elif prev_tomorrow_date == today_str and prev_tomorrow_sched:
                send_telegram(
                    f"⚠️ <b>Зміни на {today_str}</b> (Черга {group})\n\n"
                    f"<b>Новий:</b>\n{formatted_today}\n\n"
                    f"<b>Було:</b>\n{prev_tomorrow_sched}"
                )
            else:
                send_telegram(
                    f"☀️ <b>Графік на {today_str}</b> (Черга {group})\n\n"
                    f"{formatted_today}"
                )

        elif state["today_schedule"] != formatted_today:
            old_sched = state["today_schedule"]
            state["today_schedule"] = formatted_today
            send_telegram(
                f"⚠️ <b>Зміни на {today_str}</b> (Черга {group})\n\n"
                f"<b>Новий:</b>\n{formatted_today}\n\n"
                f"<b>Було:</b>\n{old_sched}"
            )

        check_reminders(strict_intervals, group, state, now)

    # 2. Графік на ЗАВТРА
    if tomorrow_str in schedules:
        group = schedules[tomorrow_str]["group"]
        formatted_tomorrow, _ = format_times_dict(schedules[tomorrow_str]["times"])

        if state["tomorrow_date"] != tomorrow_str or not state["tomorrow_schedule"]:
            state["tomorrow_date"] = tomorrow_str
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"📅 <b>Графік на завтра, {tomorrow_str}</b> (Черга {group})\n\n"
                f"{formatted_tomorrow}"
            )
        elif state["tomorrow_schedule"] != formatted_tomorrow:
            old_tom = state["tomorrow_schedule"]
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"🔄 <b>Зміни на завтра, {tomorrow_str}</b> (Черга {group})\n\n"
                f"<b>Новий:</b>\n{formatted_tomorrow}\n\n"
                f"<b>Було:</b>\n{old_tom}"
            )

    save_state(state)


if __name__ == "__main__":
    asyncio.run(main())
