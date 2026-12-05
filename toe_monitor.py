import os
import json
import time
from datetime import datetime, timedelta
import pytz
import requests

# ================= НАЛАШТУВАННЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
MY_GROUP = os.getenv("MY_GROUP", "5.2").strip()

STATE_FILE = "state.json"
TZ = pytz.timezone("Europe/Kyiv")
API_BASE = "https://api-poweron.toe.com.ua/api/a_gpv_g"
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


def fetch_toe_api(now: datetime) -> dict:
    """Отримує графіки з офіційного API Тернопільобленерго для групи MY_GROUP."""
    # Запитуємо діапазон від вчорашнього вечора до післязавтра, щоб захопити і сьогодні, і завтра
    after_dt = (now - timedelta(days=1)).strftime("%Y-%m-%dT12:00:00+00:00")
    before_dt = (now + timedelta(days=2)).strftime("%Y-%m-%dT00:00:00+00:00")

    params = {
        "before": before_dt,
        "after": after_dt,
        "group[]": MY_GROUP,
        "time": int(time.time() * 1000)
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/ld+json, application/json",
        "Origin": "https://poweron.toe.com.ua",
        "Referer": "https://poweron.toe.com.ua/"
    }

    r = requests.get(API_BASE, params=params, headers=headers, timeout=20)
    r.raise_for_status()
    data = r.json()

    schedules_by_date = {}
    for member in data.get("hydra:member", []):
        # dateGraph має формат "2026-12-05T00:00:00Z" -> беремо "2026-12-05"
        raw_date = member.get("dateGraph", "")[:10]
        if not raw_date:
            continue
        date_formatted = datetime.strptime(raw_date, "%Y-%m-%d").strftime("%d.%m.%Y")
        group_data = member.get("dataJson", {}).get(MY_GROUP, {})
        times = group_data.get("times", {})
        if times:
            schedules_by_date[date_formatted] = {
                "times": times,
                "updated_at": member.get("dateCreate", "")
            }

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

    # Групуємо сусідні інтервали, де код != "0" (тобто "1" або "10")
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
                f"   <i>(з урахуванням перемикань: {full_range})</i>"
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


def main():
    state = load_state()
    now = datetime.now(TZ)
    today_str = now.strftime("%d.%m.%Y")
    tomorrow_str = (now + timedelta(days=1)).strftime("%d.%m.%Y")

    try:
        schedules = fetch_toe_api(now)
    except Exception as e:
        print(f"Помилка запиту до API TOE: {e}")
        return

    print("Знайдені дати в API:", list(schedules.keys()))

    # 1. Графік на СЬОГОДНІ
    if today_str in schedules:
        formatted_today, today_intervals = format_times_dict(schedules[today_str]["times"])

        if state["today_date"] != today_str:
            state["today_date"] = today_str
            state["today_schedule"] = formatted_today
            state["reminded_slots"] = []
            send_telegram(
                f"☀️ <b>Графік на сьогодні ({today_str}) | Черга {MY_GROUP}:</b>\n\n"
                f"{formatted_today}"
            )
        elif state["today_schedule"] != formatted_today:
            old_sched = state["today_schedule"]
            state["today_schedule"] = formatted_today
            send_telegram(
                f"⚠️ <b>УВАГА! Зміни в графіку на сьогодні ({today_str}) для Черги {MY_GROUP}!</b>\n\n"
                f"<b>Новий графік:</b>\n{formatted_today}\n\n"
                f"<i>Попередній варіант:</i>\n{old_sched}"
            )

        check_upcoming_outage(today_intervals, MY_GROUP, state, now)

    # 2. Графік на ЗАВТРА
    if tomorrow_str in schedules:
        formatted_tomorrow, _ = format_times_dict(schedules[tomorrow_str]["times"])

        if state["tomorrow_date"] != tomorrow_str or not state["tomorrow_schedule"]:
            state["tomorrow_date"] = tomorrow_str
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"📅 <b>З'явився графік на ЗАВТРА ({tomorrow_str}) | Черга {MY_GROUP}:</b>\n\n"
                f"{formatted_tomorrow}"
            )
        elif state["tomorrow_schedule"] != formatted_tomorrow:
            old_tom = state["tomorrow_schedule"]
            state["tomorrow_schedule"] = formatted_tomorrow
            send_telegram(
                f"🔄 <b>Оновлено графік на ЗАВТРА ({tomorrow_str}) для Черги {MY_GROUP}!</b>\n\n"
                f"<b>Новий:</b>\n{formatted_tomorrow}\n\n"
                f"<i>Було:</i>\n{old_tom}"
            )

    save_state(state)


if __name__ == "__main__":
    main()
