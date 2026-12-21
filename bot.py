"""Ariina BTC: directional forecast (v4.4 — 15m primary)
Python standard library only.
Environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: BOT_DRY_RUN=1, BOT_PAIR=XBTUSDT, BOT_DATA_DIR=.
Statistical scenario only. Not a guarantee.
"""

import csv
import json
import math
import os
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
PAIR = os.getenv("BOT_PAIR", "XBTUSDT")
DRY_RUN = os.getenv("BOT_DRY_RUN") == "1"
MSK = timezone(timedelta(hours=3))
DATA_DIR = Path(os.getenv("BOT_DATA_DIR", "."))
HISTORY_FILE = DATA_DIR / "forecast_history.csv"

COLUMNS = [
    "bar_end", "slot", "price", "direction",
    "forecast", "range_low", "range_high",
    "actual", "error_usdt",
    "direction_correct", "status"
]


def get_json(url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(
        url, data=body, headers={"User-Agent": "AriinaBTC/4.4"}
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.load(response)


def candles(interval, minimum):
    url = (
        "https://api.kraken.com/0/public/OHLC?"
        + urllib.parse.urlencode({"pair": PAIR, "interval": interval})
    )
    response = get_json(url)
    if response.get("error"):
        raise RuntimeError(f"Kraken {interval}m: {response['error']}")

    result = response["result"]
    key = next(k for k in result if k != "last")
    now = time.time()
    rows = {}

    for x in result[key]:
        t = int(x[0])
        if t + interval * 60 > now:
            continue
        row = {
            "t": t,
            "o": float(x[1]),
            "h": float(x[2]),
            "l": float(x[3]),
            "c": float(x[4]),
            "v": float(x[6]),
        }
        if not all(math.isfinite(row[k]) for k in ("o", "h", "l", "c", "v")):
            continue
        if row["l"] <= 0 or row["h"] < row["l"] or row["v"] < 0:
            continue
        if not (row["l"] <= row["o"] <= row["h"] and row["l"] <= row["c"] <= row["h"]):
            continue
        rows[t] = row

    result = [rows[t] for t in sorted(rows)]
    if len(result) < minimum:
        raise RuntimeError(f"Недостаточно свечей {interval}м: {len(result)}")

    recent = result[-minimum:]
    if any(b["t"] - a["t"] != interval * 60 for a, b in zip(recent, recent[1:])):
        raise RuntimeError(f"Пропуски свечей {interval}м")

    if now - (recent[-1]["t"] + interval * 60) > interval * 120 + 60:
        raise RuntimeError(f"Устаревшие свечи {interval}м")

    return result


def ema(values, period):
    value = sum(values[:period]) / period
    k = 2 / (period + 1)
    for x in values[period:]:
        value += (x - value) * k
    return value


def atr(rows, period=14):
    tr = [
        max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"]))
        for a, b in zip(rows, rows[1:])
    ]
    value = sum(tr[:period]) / period
    for x in tr[period:]:
        value = (value * (period - 1) + x) / period
    return value


def rsi(rows, period=14):
    closes = [x["c"] for x in rows]
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gains = sum(max(x, 0) for x in changes[:period]) / period
    losses = sum(max(-x, 0) for x in changes[:period]) / period
    for x in changes[period:]:
        gains = (gains * (period - 1) + max(x, 0)) / period
        losses = (losses * (period - 1) + max(-x, 0)) / period
    if gains == losses == 0:
        return 50.0
    if losses == 0:
        return 100.0
    if gains == 0:
        return 0.0
    return 100 / (1 + losses / gains)


def trend(rows):
    closes = [x["c"] for x in rows]
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    band = max(atr(rows) * 0.15, closes[-1] * 0.00025)
    if fast - slow > band and closes[-1] > slow:
        return 1
    if slow - fast > band and closes[-1] < slow:
        return -1
    return 0


def label(value):
    if value > 0:
        return "ВВЕРХ"
    if value < 0:
        return "ВНИЗ"
    return "БОКОВИК"


def money(value):
    return f"{value:,.0f}".replace(",", " ")


def body(c):
    return abs(c["c"] - c["o"])


def upper_wick(c):
    return c["h"] - max(c["o"], c["c"])


def lower_wick(c):
    return min(c["o"], c["c"]) - c["l"]


def is_bullish(c):
    return c["c"] > c["o"]


def is_bearish(c):
    return c["c"] < c["o"]


def detect_patterns(rows):
    """Паттерны на основном таймфрейме (15м) с взаимоисключением."""
    patterns = []
    if len(rows) < 8:
        return patterns

    a, b, c = rows[-3], rows[-2], rows[-1]
    avg_body = sum(body(x) for x in rows[-12:]) / 12
    avg_vol = sum(x["v"] for x in rows[-12:]) / 12
    vol_ok = c["v"] > avg_vol * 1.15

    # Поглощения
    if (is_bearish(b) and is_bullish(c)
            and c["c"] >= b["o"] and c["o"] <= b["c"]
            and body(c) > body(b) * 1.15 and vol_ok):
        strength = 3 if c["v"] > avg_vol * 1.6 else 2
        patterns.append(("Бычье поглощение", strength, 1))
        return patterns

    if (is_bullish(b) and is_bearish(c)
            and c["c"] <= b["o"] and c["o"] >= b["c"]
            and body(c) > body(b) * 1.15 and vol_ok):
        strength = 3 if c["v"] > avg_vol * 1.6 else 2
        patterns.append(("Медвежье поглощение", strength, -1))
        return patterns

    # Молот / пинбары
    is_hammer = (lower_wick(c) > body(c) * 2.2
                 and upper_wick(c) < body(c) * 0.35
                 and body(c) < avg_body * 1.1 and vol_ok)

    is_bearish_pin = (upper_wick(c) > body(c) * 2.2
                      and lower_wick(c) < body(c) * 0.35
                      and body(c) < avg_body * 1.1 and vol_ok)

    is_bullish_pin = (lower_wick(c) > body(c) * 2.5
                      and upper_wick(c) < body(c) * 0.3 and vol_ok)

    if is_hammer:
        patterns.append(("Молот", 2 if c["v"] > avg_vol * 1.4 else 1, 1))
    elif is_bullish_pin:
        patterns.append(("Бычий пинбар", 2, 1))
    elif is_bearish_pin:
        patterns.append(("Медвежий пинбар", 2 if c["v"] > avg_vol * 1.4 else 1, -1))

    # Три солдата / вороны
    if (is_bullish(a) and is_bullish(b) and is_bullish(c)
            and c["c"] > b["c"] > a["c"]
            and body(c) > avg_body * 0.8 and vol_ok):
        patterns.append(("Три солдата", 2, 1))

    if (is_bearish(a) and is_bearish(b) and is_bearish(c)
            and c["c"] < b["c"] < a["c"]
            and body(c) > avg_body * 0.8 and vol_ok):
        patterns.append(("Три вороны", 2, -1))

    return patterns


def volume_nodes(rows, bins=16):
    if len(rows) < 10:
        return []
    price_min = min(r["l"] for r in rows)
    price_max = max(r["h"] for r in rows)
    if price_max <= price_min:
        return []

    step = (price_max - price_min) / bins
    vol = [0.0] * bins

    for r in rows:
        lo, hi = r["l"], r["h"]
        if hi <= lo:
            idx = min(max(int((r["c"] - price_min) / step), 0), bins - 1)
            vol[idx] += r["v"]
            continue
        for i in range(bins):
            b_lo = price_min + i * step
            b_hi = b_lo + step
            overlap = max(0.0, min(hi, b_hi) - max(lo, b_lo))
            if overlap > 0:
                vol[i] += r["v"] * (overlap / (hi - lo))

    indexed = sorted(enumerate(vol), key=lambda x: x[1], reverse=True)
    nodes = []
    for idx, v in indexed[:3]:
        if v <= 0:
            continue
        mid = price_min + (idx + 0.5) * step
        nodes.append(mid)
    return nodes


def swing_levels(rows, lookback=12):
    if len(rows) < lookback:
        return None, None
    window = rows[-lookback:]
    return max(r["h"] for r in window), min(r["l"] for r in window)


def make_report(m15, m5, h1, h4, d1):
    price = m15[-1]["c"]
    a15 = atr(m15)
    if a15 <= 0:
        raise RuntimeError("ATR равен нулю")

    # Тренды (основной — 15м)
    trends = [trend(d1), trend(h4), trend(h1), trend(m15)]
    weights = [2.5, 3.5, 3.0, 2.5]
    score = sum(t * w for t, w in zip(trends, weights))

    # Momentum по 15м (примерно час = 4 свечи)
    momentum = price / m15[-5]["c"] - 1 if len(m15) >= 5 else 0.0
    r = rsi(m15)

    if momentum > 0.003:
        score += 1.3
    elif momentum < -0.003:
        score -= 1.3

    if r >= 62:
        score += 1.0
    elif r <= 38:
        score -= 1.0

    # Паттерны на 15м
    patterns = detect_patterns(m15)
    pattern_score = sum(p[1] * p[2] for p in patterns)
    score += pattern_score * 1.4

    # Зоны объёма
    nodes = volume_nodes(m15[-24:], bins=14)
    if nodes:
        nearest = min(nodes, key=lambda x: abs(x - price))
        dist = abs(nearest - price) / price
        if dist < 0.002:
            if score > 0:
                score += 0.6
            elif score < 0:
                score -= 0.6

    # Объём (смотрим и 15м, и 5м для шока)
    vol_1h = sum(x["v"] for x in m15[-4:])
    vol_prev = sum(x["v"] for x in m15[-8:-4]) if len(m15) >= 8 else vol_1h
    vol_ratio = vol_1h / vol_prev if vol_prev > 0 else 1.0

    # Низкий объём → сильно режем уверенность
    low_volume = vol_ratio < 0.45
    if low_volume:
        score *= 0.4

    shock = abs(momentum) >= 0.012 or vol_ratio >= 3.5

    # --- Жёсткая логика направления ---
    raw_direction = 0
    if score >= 7.5:
        raw_direction = 1
    elif score <= -7.5:
        raw_direction = -1
    elif score >= 4.5:
        raw_direction = 1
    elif score <= -4.5:
        raw_direction = -1

    # Конфликт 15м со старшими
    m15_trend = trends[3]
    if raw_direction != 0 and m15_trend != 0 and m15_trend != raw_direction:
        if abs(score) < 9.0:
            raw_direction = 0
        else:
            score *= 0.5

    # Без паттерна на 15м — почти не даём направление
    if raw_direction != 0 and not patterns and abs(score) < 8.5:
        raw_direction = 0

    # Низкий объём → боковик
    if low_volume:
        raw_direction = 0

    if raw_direction > 0:
        direction = 1
        strength = "высокая" if abs(score) >= 8.5 else "умеренная"
    elif raw_direction < 0:
        direction = -1
        strength = "высокая" if abs(score) >= 8.5 else "умеренная"
    else:
        direction = 0
        strength = "низкая"

    # Диапазон (ориентир на 30–60 мин)
    move = max(a15 * math.sqrt(3), price * 0.0012)
    projected = price + direction * move * min(abs(score) / 9.5, 1.0)

    swing_high, swing_low = swing_levels(m15, 10)
    recent = m15[-8:]
    support = min(x["l"] for x in recent)
    resistance = max(x["h"] for x in recent)

    if direction > 0:
        projected = max(projected, resistance + move * 0.2)
        low = price - move * 0.6
        high = projected + move * 0.35
    elif direction < 0:
        projected = min(projected, support - move * 0.2)
        high = price + move * 0.6
        low = projected - move * 0.35
    else:
        low = support
        high = resistance
        projected = price

    low = max(0.0, low)

    now = datetime.now(MSK)
    until = now + timedelta(minutes=45)

    lines = [
        "АРИИНА | BTC/USDT",
        "НАПРАВЛЕНИЕ НА БЛИЖАЙШИЕ 30–60 МИН (v4.4 — 15м основной)",
        "",
        f"Составлен: {now:%d.%m %H:%M} МСК | актуально примерно до {until:%H:%M} МСК",
        f"Цена: {money(price)} USDT",
        "",
        f"ОСНОВНОЕ НАПРАВЛЕНИЕ: {label(direction)} | сила: {strength}",
    ]

    if direction != 0:
        lines.append(f"Ориентир: {money(projected)} USDT")
        lines.append(f"Рабочий диапазон: {money(low)} – {money(high)} USDT")
    else:
        lines.append(f"Ближайший диапазон: {money(support)} – {money(resistance)} USDT")

    lines.append("")
    lines.append("КЛЮЧЕВЫЕ ЗОНЫ:")
    if swing_high:
        lines.append(f"  Сопротивление / стопы сверху: ≈ {money(swing_high)}")
    if swing_low:
        lines.append(f"  Поддержка / стопы снизу: ≈ {money(swing_low)}")
    if nodes:
        lines.append(f"  Зоны высокого объёма: {', '.join(money(n) for n in nodes[:2])}")

    lines.append("")
    lines.append("СЦЕНАРИИ:")
    if direction > 0:
        lines.append(f"  Рост: закрепление выше {money(resistance)} → цель ≈ {money(projected)}")
        lines.append(f"  Отмена: уверенное закрытие ниже {money(support)}")
    elif direction < 0:
        lines.append(f"  Падение: закрепление ниже {money(support)} → цель ≈ {money(projected)}")
        lines.append(f"  Отмена: уверенное закрытие выше {money(resistance)}")
    else:
        lines.append(f"  Боковик пока цена между {money(support)} и {money(resistance)}")
        lines.append("  Направление только при сильном согласии + подтверждённом паттерне на 15м")

    if patterns:
        pat_text = "; ".join(f"{p[0]} (сила {p[1]})" for p in patterns)
        lines.append("")
        lines.append(f"Свечные паттерны 15м: {pat_text}")
    else:
        lines.append("")
        lines.append("Свечные паттерны 15м: явных подтверждённых нет")

    lines.append("")
    lines.append(
        f"Основания: 1д {label(trends[0])}, 4ч {label(trends[1])}, "
        f"1ч {label(trends[2])}, 15м {label(trends[3])}; "
        f"RSI {r:.0f}, Δ≈1ч {momentum*100:+.2f}%, объём {vol_1h:.2f} BTC ({vol_ratio:.1f}×)"
    )
    lines.append(f"ATR(15м): {a15:.1f} USDT")

    if low_volume:
        lines.append("")
        lines.append("⚠ Низкий объём — сигнал сильно ослаблен, направление сброшено.")

    if shock:
        lines.append("")
        lines.append("⚠ ВНИМАНИЕ: резкое движение или аномальный объём. Надёжность снижена.")

    lines.extend([
        "",
        "Реальные ликвидационные карты и стакан не подключены.",
        "Это строгий расчётный сценарий по структуре и паттернам.",
        "Не гарантия и не торговая команда."
    ])

    prediction = {
        "bar_end": str(m15[-1]["t"] + 900),
        "slot": str(int(time.time()) // 1800),
        "price": f"{price:.2f}",
        "direction": label(direction),
        "forecast": f"{projected:.2f}",
        "range_low": f"{low:.2f}",
        "range_high": f"{high:.2f}",
        "actual": "",
        "error_usdt": "",
        "direction_correct": "",
        "status": "pending"
    }

    return "\n".join(lines), prediction


def load_history():
    if not HISTORY_FILE.exists():
        return []
    with HISTORY_FILE.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            raise RuntimeError("Неверный формат истории прогнозов")
        return list(reader)


def save_history(rows):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".forecast_", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, HISTORY_FILE)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def evaluate(history, m15):
    close_by_end = {c["t"] + 900: c["c"] for c in m15}
    for row in history:
        if row["status"] != "pending":
            continue
        t0 = int(row["bar_end"])
        t1 = t0 + 3600
        if t1 not in close_by_end:
            if m15[-1]["t"] + 900 > t1:
                row["status"] = "unverifiable"
            continue
        actual = close_by_end[t1]
        original = float(row["price"])
        forecast = float(row["forecast"])
        if actual > original * 1.001:
            actual_direction = "ВВЕРХ"
        elif actual < original * 0.999:
            actual_direction = "ВНИЗ"
        else:
            actual_direction = "БОКОВИК"
        row["actual"] = f"{actual:.2f}"
        row["error_usdt"] = f"{abs(actual - forecast):.2f}"
        row["direction_correct"] = "yes" if actual_direction == row["direction"] else "no"
        row["status"] = "evaluated"


def stats(history):
    evaluated = [r for r in history if r["status"] == "evaluated"]
    if not evaluated:
        return "Проверка: пока нет завершённых часовых прогнозов."
    correct = sum(r["direction_correct"] == "yes" for r in evaluated)
    mean_error = sum(float(r["error_usdt"]) for r in evaluated) / len(evaluated)
    return (
        f"История: {correct}/{len(evaluated)} направлений совпали; "
        f"средняя ошибка {mean_error:.0f} USDT."
    )


def main():
    # Основной — 15м, 5м только вспомогательный
    m15 = candles(15, 40)
    m5 = candles(5, 60)
    h1 = candles(60, 40)
    h4 = candles(240, 40)
    d1 = candles(1440, 40)

    report, prediction = make_report(m15, m5, h1, h4, d1)
    history = load_history()
    evaluate(history, m15)

    current_slot = prediction["slot"]
    if any(row["slot"] == current_slot for row in history):
        if not DRY_RUN:
            save_history(history)
        print("Получасовой слот уже обработан, дубль не отправлен")
        return

    report += "\n" + stats(history)

    # Отправляем в Telegram только раз в час (в начале часа)
    now = datetime.now(MSK)
    send_now = now.minute < 8   # отправляем только в первые 8 минут часа

    if DRY_RUN:
        print(report)
        print("Тест: Telegram и история не изменены")
        print(f"Режим отправки: {'ДА' if send_now else 'НЕТ (только анализ)'}")
        return

    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Нужны TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID")

    if send_now:
        response = get_json(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            {"chat_id": CHAT_ID, "text": report}
        )
        if not response.get("ok"):
            raise RuntimeError("Telegram не подтвердил отправку")
        print("Прогноз отправлен в Telegram")
    else:
        print("Анализ выполнен, SMS не отправлялось (не начало часа)")

    history.append(prediction)
    save_history(history)
    print("Журнал обновлён")


if __name__ == "__main__":
    main()
