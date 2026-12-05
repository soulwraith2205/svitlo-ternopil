import os
import re
import json
import asyncio
from datetime import datetime, timedelta
import pytz
import requests
from playwright.async_api import async_playwright

# ================= НАЛАШТУВАННЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
MY_GROUP = os.getenv("MY_GROUP", "5.2")

# Дані з GitHub Secrets (обов'язково заповни їх у Settings -> Secrets!)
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


async def fill_autocomplete(page, input_locator, value: str, field_name: str):
    """Вводить текст у React/MUI autocomplete поле сайту TOE та обирає перший варіант."""
    await input_locator.click()
    await input_locator.fill("")
    await input_locator.type(value, delay=80)
    await page.wait_for_timeout(1500)

    # Пробуємо клікнути на перший елемент випадаючого списку, якщо він з'явився
    option = page.locator("[role='option'], [role='listbox'] li, .select__option").first
    if await option.count() > 0 and await option.is_visible():
        await option.click()
    else:
        await page.keyboard.press("ArrowDown")
        await page.keyboard.press("Enter")
    await page.wait_for_timeout(1000)
    print(f"Заповнено {field_name}: {value}")


async def scrape_schedules():
    if not (CITY and STREET and HOUSE):
        print("ПОМИЛКА: Не заповнені MY_CITY, MY_STREET або MY_HOUSE у Secrets!")
        return {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="uk-UA",
            viewport={"width": 1366, "height": 900}
        )
        page = await context.new_page()

        print(f"Відкриваю {URL}...")
        await page.goto(URL, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2000)

        # Знаходимо всі активні/видимі текстові інпути форми пошуку
        inputs = page.locator("input[type='text'], input:not([type])")
        count = await inputs.count()
        print(f"Знайдено полів вводу: {count}")

        if count >= 3:
            await fill_autocomplete(page, inputs.nth(0), CITY, "Населений пункт")
            await fill_autocomplete(page, inputs.nth(1), STREET, "Вулиця")
            await fill_autocomplete(page, inputs.nth(2), HOUSE, "Будинок")

            # Натискаємо кнопку "Знайти"
            search_btn = page.locator("button:has-text('Знайти')").first
            if await search_btn.count() > 0:
                await search_btn.click()
                print("Натиснуто кнопку 'Знайти', чекаю графік...")
                await page.wait_for_timeout(3500)
        else:
            print("Не вдалося знайти 3 поля адреси на сторінці.")
            await browser.close()
            return {}

        # Виконуємо JS у браузері, щоб розпарсити картки з датами (05.12.2026 Черга 5.2)
        # та 24 часові комірки (00:00-01:00 ... 23:00-23:59) по кольорах/градієнтах/іконках
        extracted = await page.evaluate("""() => {
            const results = {};
            const allElements = Array.from(document.querySelectorAll('div, section, article'));

            // Шукаємо контейнери, які містять заголовок виду "DD.MM.YYYY Черга X.X"
            const cardContainers = allElements.filter(el => {
                const txt = el.innerText || '';
                return /\\d{2}\\.\\d{2}\\.\\d{4}\\s+Черга\\s+\\d+\\.\\d+/.test(txt) &&
                       txt.includes('00:00') &&
                       txt.includes('23:00') &&
                       el.querySelectorAll('*').length < 250;
            });

            // Беремо найменші (найбільш специфічні) контейнери для кожної дати
            const uniqueCards = {};
            for (const card of cardContainers) {
                const match = card.innerText.match(/(\\d{2}\\.\\d{2}\\.\\d{4})\\s+Черга\\s+(\\d+\\.\\d+)/);
                if (!match) continue;
                const dateKey = match[1];
                const groupName = match[2];
                if (!uniqueCards[dateKey] || card.innerText.length < uniqueCards[dateKey].el.innerText.length) {
                    uniqueCards[dateKey] = { el: card, group: groupName };
                }
            }

            for (const [dateKey, info] of Object.entries(uniqueCards)) {
                const card = info.el;
                const timeSlots = [];

                // Шукаємо всі блоки, що містять інтервал часу, напр. "12:00\\n13:00"
                const blocks = Array.from(card.querySelectorAll('div'));
                for (const b of blocks) {
                    const t = (b.innerText || '').trim();
                    const m = t.match(/^(\\d{2}:\\d{2})\\s*(\\d{2}:\\d{2})$/);
                    if (m && b.children.length <= 3) {
                        // Шукаємо візуальну плашку всередині цього блоку (останній або кольоровий дочірній елемент)
                        const children = Array.from(b.querySelectorAll('div, span'));
                        let status = 'on'; // подача електроенергії (білий)

                        for (const ch of children) {
                            const style = window.getComputedStyle(ch);
                            const bg = style.backgroundColor || '';
                            const bgImg = style.backgroundImage || '';
                            const cls = (ch.className || '').toString().toLowerCase();

                            // Якщо є лінійний градієнт (сіро-синій або біло-сірий) -> час на перемикання (30 хв)
                            if (bgImg.includes('gradient')) {
                                // Визначаємо, яка половина темна (вимкнення)
                                // На скріншоті: 12:00-13:00 (сірий зліва, темний справа -> вимкнення з 12:30)
                                // 15:00-16:00 (темний зліва, сірий справа -> вимкнення до 15:30)
                                status = 'switch:' + bgImg;
                                break;
                            }
                            // Темно-синій фон (rgb(27, 29, 77) або схожий темний колір) -> повне вимкнення
                            const rgb = bg.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                            if (rgb) {
                                const r = parseInt(rgb[1]), g = parseInt(rgb[2]), bl = parseInt(rgb[3]);
                                // Темний колір (сума каналів мала, не білий і не прозорий)
                                if ((r + g + bl) > 0 && (r + g + bl) < 250) {
                                    status = 'off';
                                    break;
                                }
                                // Сірий колір перемикання
                                if (r > 130 && r < 210 && Math.abs(r - g) < 15) {
                                    status = 'switch';
                                    break;
                                }
                            }
                        }

                        timeSlots.push({
                            start: m[1],
                            end: m[2],
                            status: status
                        });
                    }
                }

                // Прибираємо дублікати слотів по start часу
                const seen = new Set();
                const cleanSlots = [];
                for (const s of timeSlots) {
                    if (!seen.has(s.start)) {
                        seen.add(s.start);
                        cleanSlots.push(s);
                    }
                }

                results[dateKey] = {
                    group: info.group,
                    slots: cleanSlots
                };
            }
            return results;
        }""")

        await browser.close()
        return extracted


def format_slots_to_intervals(slots: list) -> tuple[str, list]:
    """
    Перетворює 24 годинні клітинки на зрозумілі інтервали відключень:
    - 'off' -> повна година без світла
    - 'switch' -> 30 хв на перемикання (можлива відсутність)
    Повертає: (текст для Telegram, список інтервалів [(start, end), ...])
    """
    if not slots:
        return "Не вдалося розпізнати слоти (перевір скріншот/верстку).", []

    # Будуємо 48 півгодинних інтервалів за добу
    half_hours = []
    for s in slots:
        h = int(s["start"].split(":")[0])
        st = s["status"]
        if st == "off":
            half_hours.append((h * 60, h * 60 + 30, "off"))
            half_hours.append((h * 60 + 30, (h + 1) * 60, "off"))
        elif st.startswith("switch"):
            # Перевіряємо, чи це початок відключення (сірий -> темний) чи кінець (темний -> сірий)
            # Якщо попередня година була 'on', то перші 30 хв — перемикання, другі 30 хв — вже без світла
            prev_off = len(half_hours) > 0 and half_hours[-1][2] in ("off", "switch")
            if not prev_off:
                half_hours.append((h * 60, h * 60 + 30, "switch"))
                half_hours.append((h * 60 + 30, (h + 1) * 60, "off"))
            else:
                half_hours.append((h * 60, h * 60 + 30, "off"))
                half_hours.append((h * 60 + 30, (h + 1) * 60, "switch"))
        else:
            half_hours.append((h * 60, h * 60 + 30, "on"))
            half_hours.append((h * 60 + 30, (h + 1) * 60, "on"))

    def fmt_min(m: int) -> str:
        if m >= 1440:
            return "23:59"
        return f"{m // 60:02d}:{m % 60:02d}"

    # Групуємо сусідні інтервали без світла (off + switch)
    outage_blocks = []
    current_start = None
    current_end = None
    strict_off_start = None
    strict_off_end = None

    for start_m, end_m, state in half_hours:
        if state in ("off", "switch"):
            if current_start is None:
                current_start = start_m
            current_end = end_m
            if state == "off":
                if strict_off_start is None:
                    strict_off_start = start_m
                strict_off_end = end_m
        else:
            if current_start is not None:
                outage_blocks.append((current_start, current_end, strict_off_start, strict_off_end))
                current_start = current_end = strict_off_start = strict_off_end = None

    if current_start is not None:
        outage_blocks.append((current_start, current_end, strict_off_start, strict_off_end))

    if not outage_blocks:
        return "🟢 <b>Відключень не заплановано!</b> Світло має бути весь день.", []

    lines = []
    alert_intervals = []
    for c_start, c_end, s_start, s_end in outage_blocks:
        full_range = f"{fmt_min(c_start)} – {fmt_min(c_end)}"
        alert_intervals.append((fmt_min(c_start), fmt_min(c_end)))
        if s_start is not None and (s_start != c_start or s_end != c_end):
            lines.append(
                f"🔴 <b>{fmt_min(s_start)} – {fmt_min(s_end)}</b> — гарантоване вимкнення\n"
                f"   <i>(з урахуванням перемикань: {full_range})</i>"
            )
        else:
            lines.append(f"🔴 <b>{full_range}</b> — вимкнення електроенергії")

    return "\n".join(lines), alert_intervals


def check_upcoming_outage(intervals: list, group: str, state: dict, now: datetime):
    today_key = now.strftime("%Y-%m-%d")
    for start_str, end_str in intervals:
        hour, minute = map(int, start_str.split(":"))
        outage_start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff_minutes = (outage_start - now).total_seconds() / 60

        slot_id = f"{today_key}_{start_str}"
        if 3 <= diff_minutes <= 20 and slot_id not in state["reminded_slots"]:
            send_telegram(
                f"⏳ <b>Нагадування (Черга {group})!</b>\n"
                f"Через ~{int(diff_minutes)} хв (о <b>{start_str}</b>) починається період перемикання/вимкнення світла (до <b>{end_str}</b>).\n"
                f"🔌 Встигни поставити на зарядку павербанки!"
            )
            state["reminded_slots"].append(slot_id)


async def main():
    state = load_state()
    now = datetime.now(TZ)
    today_str = now.strftime("%d.%m.%Y")
    tomorrow_str = (now + timedelta(days=1)).strftime("%d.%m.%Y")

    data = await scrape_schedules()
    print("Отримані дані з сайту:", json.dumps(data, ensure_ascii=False))

    # 1. Обробка графіка на СЬОГОДНІ
    if today_str in data:
        group = data[today_str].get("group", MY_GROUP)
        formatted_today, today_intervals = format_slots_to_intervals(data[today_str]["slots"])

        if state["today_date"] != today_str:
            state["today_date"] = today_str
            state["today_schedule"] = formatted_today
            state["reminded_slots"] = []
            send_telegram(
                f"☀️ <b>Графік на сьогодні ({today_str}) | Черга {group}:</b>\n\n"
                f"{formatted_today}"
            )
        elif state["today_schedule"] != formatted_today:
            old_sched = state["today_schedule"]
            state["today_schedule"] = formatted_today
            send_telegram(
                f"⚠️ <b>УВАГА! Зміни в графіку на сьогодні ({today_str}) для Черги {group}!</b>\n\n"
                f"<b>Новий графік:</b>\n{formatted_today}\n\n"
                f"<i>Попередній варіант:</i>\n{old_sched}"
            )

        check_upcoming_outage(today_intervals, group, state, now)

    # 2. Обробка графіка на ЗАВТРА
    if tomorrow_str in data:
        group = data[tomorrow_str].get("group", MY_GROUP)
        formatted_tomorrow, _ = format_slots_to_intervals(data[tomorrow_str]["slots"])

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
