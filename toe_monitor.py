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
        "reminded_slots": [],
        "last_error": ""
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


async def scrape_schedules():
    if not (CITY and STREET and HOUSE):
        return None, "Не заповнені секрети MY_CITY, MY_STREET або MY_HOUSE у налаштуваннях GitHub!"

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="uk-UA",
            viewport={"width": 1366, "height": 1400}
        )
        page = await context.new_page()

        print(f"Відкриваю {URL}...")
        await page.goto(URL, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2000)

        try:
            await fill_select_by_index(page, 0, CITY, "Населений пункт")
            await fill_select_by_index(page, 1, STREET, "Вулиця")
            await fill_select_by_index(page, 2, HOUSE, "Будинок")

            search_btn = page.locator("button:has-text('Знайти')").first
            await search_btn.click()
            print("Натиснуто кнопку 'Знайти', чекаю графік...")
            await page.wait_for_timeout(4500)
        except Exception as e:
            await browser.close()
            return None, f"Помилка при виборі адреси: {e}"

        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1000)

        extracted = await page.evaluate("""() => {
            const results = {};
            const allElements = Array.from(document.querySelectorAll('*'));

            const headers = allElements.filter(el => {
                if (el.children.length > 5) return false;
                const txt = (el.innerText || '').trim();
                return /^\\d{2}\\.\\d{2}\\.\\d{4}\\s+Черга\\s+\\d+\\.\\d+$/.test(txt);
            });

            for (const h of headers) {
                const match = h.innerText.trim().match(/^(\\d{2}\\.\\d{2}\\.\\d{4})\\s+Черга\\s+(\\d+\\.\\d+)$/);
                if (!match) continue;
                const dateKey = match[1];
                const groupName = match[2];

                let card = h.parentElement;
                for (let step = 0; step < 6 && card; step++) {
                    if ((card.innerText || '').includes('00:00') && (card.innerText || '').includes('23:00')) {
                        break;
                    }
                    card = card.parentElement;
                }
                if (!card) continue;

                const slotMap = {};
                // Шукаємо БУДЬ-ЯКИЙ тег усередині картки (div, td, li, section), який містить пару часів (напр. 12:00 і 13:00)
                const candidates = Array.from(card.querySelectorAll('*')).filter(el => {
                    const t = (el.innerText || '').trim();
                    return /^\\d{2}:\\d{2}[\\s\\S]{1,5}\\d{2}:\\d{2}$/.test(t);
                });

                for (const cell of candidates) {
                    const t = (cell.innerText || '').trim();
                    const m = t.match(/^(\\d{2}:\\d{2})[\\s\\S]{1,5}(\\d{2}:\\d{2})$/);
                    if (!m) continue;
                    const startTime = m[1];
                    const endTime = m[2];

                    // Перевіряємо всі елементи всередині клітинки + сусідній знизу елемент (якщо час і плашка в сусідніх блоках)
                    let nodesToCheck = [cell, ...Array.from(cell.querySelectorAll('*'))];
                    if (cell.nextElementSibling && !(cell.nextElementSibling.innerText || '').match(/\\d{2}:\\d{2}/)) {
                        nodesToCheck.push(cell.nextElementSibling, ...Array.from(cell.nextElementSibling.querySelectorAll('*')));
                    }

                    let hasDark = false;
                    let hasGrey = false;
                    let hasGradient = false;
                    let hasYellowIcon = false;
                    let hasWhiteCrossedIcon = false;

                    for (const ch of nodesToCheck) {
                        const style = window.getComputedStyle(ch);
                        const bg = style.backgroundColor || '';
                        const bgImg = style.backgroundImage || '';
                        const fill = ch.getAttribute ? (ch.getAttribute('fill') || '') : '';
                        const stroke = ch.getAttribute ? (ch.getAttribute('stroke') || '') : '';

                        if (bgImg && bgImg !== 'none' && bgImg.includes('gradient')) {
                            hasGradient = true;
                        }

                        const rgb = bg.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?/);
                        if (rgb) {
                            const alpha = rgb[4] !== undefined ? parseFloat(rgb[4]) : 1;
                            if (alpha > 0.1) {
                                const r = parseInt(rgb[1]), g = parseInt(rgb[2]), bl = parseInt(rgb[3]);
                                // Темно-синій колір вимкнення
                                if ((r + g + bl) < 280) {
                                    hasDark = true;
                                }
                                // Сірий колір перемикання (приблизно rgb(166,166,166) або rgb(156,163,175))
                                else if (r > 110 && r < 225 && Math.abs(r - g) < 25 && Math.abs(g - bl) < 25) {
                                    hasGrey = true;
                                }
                            }
                        }

                        // Перевірка SVG-іконки блискавки
                        if (fill.toLowerCase().includes('ff') || fill.toLowerCase().includes('yellow') || fill.toLowerCase().includes('facc') || fill.toLowerCase().includes('eab')) {
                            hasYellowIcon = true;
                        }
                        if (ch.tagName && ch.tagName.toLowerCase() === 'line') {
                            hasWhiteCrossedIcon = true;
                        }
                    }

                    let status = 'on';
                    if (hasGradient || (hasDark && hasGrey) || (hasGrey && !hasDark && !hasYellowIcon)) {
                        status = 'switch';
                    } else if (hasDark || hasWhiteCrossedIcon) {
                        status = 'off';
                    } else if (hasYellowIcon) {
                        status = 'on';
                    }

                    // Зберігаємо найточніший результат (якщо клітинка знайшла колір/іконку, вона перезапише порожній 'on')
                    if (!slotMap[startTime] || status !== 'on') {
                        slotMap[startTime] = {
                            start: startTime,
                            end: endTime,
                            status: status
                        };
                    }
                }

                // Якщо все одно не знайшло через парний текст, зберігаємо шматок HTML першої клітинки для відладки
                let debugHtml = '';
                if (Object.keys(slotMap).length === 0) {
                    debugHtml = card.innerHTML.slice(0, 600);
                }

                results[dateKey] = {
                    group: groupName,
                    slots: Object.values(slotMap).sort((a, b) => a.start.localeCompare(b.start)),
                    debugHtml: debugHtml
                };
            }
            return results;
        }""")

        await browser.close()
        return extracted, ""


def format_slots_to_intervals(slots: list) -> tuple[str, list]:
    if not slots:
        return "Не вдалося розпізнати слоти (перевір верстку).", []

    half_hours = []
    for s in slots:
        h = int(s["start"].split(":")[0])
        st = s["status"]
        if st == "off":
            half_hours.append((h * 60, h * 60 + 30, "off"))
            half_hours.append((h * 60 + 30, (h + 1) * 60, "off"))
        elif st.startswith("switch"):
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

    data, error_msg = await scrape_schedules()
    print("Отримані дані з сайту:", json.dumps(data, ensure_ascii=False))

    if error_msg:
        print("ДІАГНОСТИКА:", error_msg)
        if state.get("last_error") != error_msg:
            state["last_error"] = error_msg
            send_telegram(f"🛠 <b>Діагностика бота:</b>\n{error_msg}")
        save_state(state)
        return

    state["last_error"] = ""

    # 1. Обробка графіка на СЬОГОДНІ
    if today_str in data:
        group = data[today_str].get("group", MY_GROUP)
        formatted_today, today_intervals = format_slots_to_intervals(data[today_str]["slots"])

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
