"""Ariina BTC v6.1 — Toobit public API, 15m, расширенные паттерны.
Python standard library only. No API keys required.
Environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""

import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
MSK = timezone(timedelta(hours=3))

SYMBOL = "BTCUSDT"
INTERVAL = "15m"
ANALYZE_EVERY = 900      # анализ каждые 15 минут
SEND_EVERY = 1800        # отчёт каждые 30 минут


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "AriinaBTC/6.1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def send_telegram(text):
    if not TOKEN or not CHAT_ID:
        print("Нет TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML"
    }).encode()
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=15) as r:
        resp = json.load(r)
    if not resp.get("ok"):
        raise RuntimeError(f"Telegram: {resp}")


def get_klines(limit=120):
    url = (
        "https://api.toobit.com/quote/v1/klines?"
        + urllib.parse.urlencode({
            "symbol": SYMBOL,
            "interval": INTERVAL,
            "limit": limit
        })
    )
    data = get_json(url)
    if isinstance(data, dict):
        rows = data.get("data") or data.get("result") or []
    else:
        rows = data
    if not rows or len(rows) < 40:
        raise RuntimeError(f"Toobit: мало свечей ({len(rows) if rows else 0})")
    return rows


def ema(values, period):
    v = sum(values[:period]) / period
    k = 2 / (period + 1)
    for x in values[period:]:
        v += (x - v) * k
    return v


def atr(rows, period=14):
    tr = []
    for i in range(1, len(rows)):
        h, l, pc = float(rows[i][2]), float(rows[i][3]), float(rows[i-1][4])
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    v = sum(tr[:period]) / period
    for x in tr[period:]:
        v = (v * (period - 1) + x) / period
    return v


def rsi(closes, period=14):
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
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


def trend(closes):
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    band = closes[-1] * 0.0003
    if fast - slow > band and closes[-1] > slow:
        return 1
    if slow - fast > band and closes[-1] < slow:
        return -1
    return 0


def body(c):
    return abs(float(c[4]) - float(c[1]))


def upper_wick(c):
    return float(c[2]) - max(float(c[1]), float(c[4]))


def lower_wick(c):
    return min(float(c[1]), float(c[4])) - float(c[3])


def is_bull(c):
    return float(c[4]) > float(c[1])


def is_bear(c):
    return float(c[4]) < float(c[1])


# ==================== РАСШИРЕННЫЕ ПАТТЕРНЫ ====================
def detect_patterns(rows):
    pats = []
    if len(rows) < 12:
        return pats

    a, b, c = rows[-4], rows[-3], rows[-2]  # для 3-свечных
    x, y, z = rows[-3], rows[-2], rows[-1]  # последние три
    last = rows[-1]

    avg_body = sum(body(r) for r in rows[-12:]) / 12
    avg_vol = sum(float(r[5]) for r in rows[-12:]) / 12
    vol_ok = float(last[5]) > avg_vol * 1.05

    # --- Поглощения ---
    if (is_bear(y) and is_bull(z)
            and float(z[4]) >= float(y[1]) and float(z[1]) <= float(y[4])
            and body(z) > body(y) * 1.05 and vol_ok):
        pats.append(("Бычье поглощение", 2, 1))
    elif (is_bull(y) and is_bear(z)
          and float(z[4]) <= float(y[1]) and float(z[1]) >= float(y[4])
          and body(z) > body(y) * 1.05 and vol_ok):
        pats.append(("Медвежье поглощение", 2, -1))

    # --- Молот / падающая звезда ---
    if (lower_wick(z) > body(z) * 1.6 and upper_wick(z) < body(z) * 0.6
            and body(z) < avg_body * 1.5 and vol_ok):
        pats.append(("Молот", 2, 1))
    elif (upper_wick(z) > body(z) * 1.6 and lower_wick(z) < body(z) * 0.6
          and body(z) < avg_body * 1.5 and vol_ok):
        pats.append(("Падающая звезда / медвежий пинбар", 2, -1))

    # --- Пинбары (без объёмного фильтра, чтобы не пропускать) ---
    if lower_wick(z) > body(z) * 2.0 and upper_wick(z) < body(z) * 0.4:
        pats.append(("Бычий пинбар", 2, 1))
    elif upper_wick(z) > body(z) * 2.0 and lower_wick(z) < body(z) * 0.4:
        pats.append(("Медвежий пинбар", 2, -1))

    # --- Три белых солдата / три чёрные вороны ---
    if (is_bull(x) and is_bull(y) and is_bull(z)
            and float(z[4]) > float(y[4]) > float(x[4])
            and body(z) > avg_body * 0.6 and vol_ok):
        pats.append(("Три белых солдата", 2, 1))
    elif (is_bear(x) and is_bear(y) and is_bear(z)
          and float(z[4]) < float(y[4]) < float(x[4])
          and body(z) > avg_body * 0.6 and vol_ok):
        pats.append(("Три чёрные вороны", 2, -1))

    # --- Утренняя / вечерняя звезда (3 свечи) ---
    # Утренняя: a - чёрная, b - маленькая/доджи, c - белая, закрытие выше середины a
    if (is_bear(x) and body(y) < avg_body * 0.5 and is_bull(z)
            and float(z[4]) > (float(x[1]) + float(x[4])) / 2):
        pats.append(("Утренняя звезда", 3, 1))
    # Вечерняя: a - белая, b - маленькая/доджи, c - чёрная, закрытие ниже середины a
    elif (is_bull(x) and body(y) < avg_body * 0.5 and is_bear(z)
          and float(z[4]) < (float(x[1]) + float(x[4])) / 2):
        pats.append(("Вечерняя звезда", 3, -1))

    # --- Доджи (неопределённость) ---
    if body(z) < avg_body * 0.15:
        pats.append(("Доджи", 1, 0))

    # Убираем дубли (например, "Молот" и "Бычий пинбар" одновременно)
    seen = set()
    unique = []
    for p in pats:
        if p[0] not in seen:
            seen.add(p[0])
            unique.append(p)
    return unique


# ==================== ТЕПЛОВАЯ КАРТА СТОПОВ ====================
def stop_heatmap(rows, price, bins=12):
    if len(rows) < 20:
        return [], []
    highs = [float(r[2]) for r in rows[-30:]]
    lows = [float(r[3]) for r in rows[-30:]]

    def cluster(levels, price_ref, above=True):
        if not levels:
            return []
        min_v, max_v = min(levels), max(levels)
        if max_v <= min_v:
            return []
        step = (max_v - min_v) / bins
        buckets = [0] * bins
        for lv in levels:
            idx = min(max(int((lv - min_v) / step), 0), bins - 1)
            buckets[idx] += 1
        zones = []
        for i, cnt in enumerate(buckets):
            if cnt >= 2:
                mid = min_v + (i + 0.5) * step
                if above and mid > price_ref:
                    zones.append((mid, cnt))
                elif not above and mid < price_ref:
                    zones.append((mid, cnt))
        zones.sort(key=lambda t: t[1], reverse=True)
        return zones[:3]

    return cluster(highs, price, True), cluster(lows, price, False)


def volume_anomalies(rows, price):
    if len(rows) < 20:
        return []
    vols = [float(r[5]) for r in rows[-24:]]
    avg = sum(vols) / len(vols) if vols else 1
    anomalies = []
    for r in rows[-24:]:
        if float(r[5]) > avg * 2.5:
            anomalies.append((float(r[2]) + float(r[3])) / 2)
    if not anomalies:
        return []
    anomalies.sort()
    clustered = []
    cur = [anomalies[0]]
    for a in anomalies[1:]:
        if abs(a - cur[-1]) / price < 0.002:
            cur.append(a)
        else:
            clustered.append(sum(cur) / len(cur))
            cur = [a]
    clustered.append(sum(cur) / len(cur))
    return clustered[:3]


# ==================== АНАЛИЗ ====================
def make_report():
    rows = get_klines(120)
    closes = [float(x[4]) for x in rows]
    price = closes[-1]
    a15 = atr(rows)
    if a15 <= 0:
        raise RuntimeError("ATR=0")

    t_1h = trend(closes[-40:]) if len(closes) >= 40 else 0
    t_4h = trend(closes[-80:]) if len(closes) >= 80 else 0
    t_15m = trend(closes)

    trend_agreement = 0
    if t_1h == t_4h == t_15m and t_15m != 0:
        trend_agreement = 1
    elif t_1h == t_4h and t_15m == 0:
        trend_agreement = 0.5
    elif t_1h == t_4h and t_15m != t_1h:
        trend_agreement = -0.5

    score = t_1h * 3.0 + t_4h * 2.5 + t_15m * 2.0 + trend_agreement * 1.5

    momentum = price / closes[-5] - 1 if len(closes) >= 5 else 0.0
    if momentum > 0.0025:
        score += 1.2
    elif momentum < -0.0025:
        score -= 1.2

    r = rsi(closes)
    if r >= 58:
        score += 0.8
    elif r <= 42:
        score -= 0.8

    patterns = detect_patterns(rows)
    # Доджи (направление 0) не влияет на score, но показывается
    pat_score = sum(p[1] * p[2] for p in patterns if p[2] != 0)
    score += pat_score * 1.5

    vol_1h = sum(float(x[5]) for x in rows[-4:])
    vol_prev = sum(float(x[5]) for x in rows[-8:-4]) if len(rows) >= 8 else vol_1h
    vol_ratio = vol_1h / vol_prev if vol_prev > 0 else 1.0

    low_volume = vol_ratio < 0.30
    if low_volume:
        score *= 0.55

    shock = abs(momentum) >= 0.015 or vol_ratio >= 4.0
    if shock:
        score *= 0.75

    direction = 0
    if score >= 5.5:
        direction = 1
    elif score <= -5.5:
        direction = -1
    elif score >= 3.0 and patterns:
        direction = 1
    elif score <= -3.0 and patterns:
        direction = -1

    if direction != 0 and t_15m != 0 and t_15m != direction:
        if abs(score) < 7.5:
            direction = 0
            score *= 0.6

    if direction != 0 and not patterns and abs(score) < 6.5:
        direction = 0

    if low_volume:
        direction = 0

    if direction > 0:
        strength = "высокая" if abs(score) >= 7.5 and patterns and not shock else "умеренная"
    elif direction < 0:
        strength = "высокая" if abs(score) >= 7.5 and patterns and not shock else "умеренная"
    else:
        strength = "низкая"

    move = max(a15 * math.sqrt(3), price * 0.0012)
    projected = price + direction * move * min(abs(score) / 8.0, 1.0)

    recent = rows[-8:]
    support = min(float(x[3]) for x in recent)
    resistance = max(float(x[2]) for x in recent)

    if direction > 0:
        projected = max(projected, resistance + move * 0.15)
        low = price - move * 0.5
        high = projected + move * 0.3
    elif direction < 0:
        projected = min(projected, support - move * 0.15)
        high = price + move * 0.5
        low = projected - move * 0.3
    else:
        recent6 = rows[-6:]
        low = min(float(x[3]) for x in recent6)
        high = max(float(x[2]) for x in recent6)
        projected = price

    stops_above, stops_below = stop_heatmap(rows, price)
    vol_anom = volume_anomalies(rows, price)

    now = datetime.now(MSK)
    until = now + timedelta(minutes=45)

    def lab(d):
        return "ВВЕРХ" if d > 0 else ("ВНИЗ" if d < 0 else "БОКОВИК")

    def money(v):
        return f"{v:,.0f}".replace(",", " ")

    lines = [
        "АРИИНА | BTC/USDT (Toobit)",
        "НАПРАВЛЕНИЕ НА 30–60 МИН (v6.1 — 15м)",
        "",
        f"Составлен: {now:%d.%m %H:%M} МСК | до {until:%H:%M} МСК",
        f"Цена: {money(price)} USDT",
        "",
        f"ОСНОВНОЕ НАПРАВЛЕНИЕ: {lab(direction)} | сила: {strength}",
    ]

    if direction != 0:
        lines.append(f"Ориентир: {money(projected)} USDT")
        lines.append(f"Рабочий диапазон: {money(low)} – {money(high)} USDT")
    else:
        lines.append(f"Ближайший диапазон: {money(support)} – {money(resistance)} USDT")

    lines += [
        "",
        "КЛЮЧЕВЫЕ ЗОНЫ:",
        f"  Сопротивление: ≈ {money(resistance)}",
        f"  Поддержка: ≈ {money(support)}",
    ]

    if stops_above or stops_below:
        lines.append("")
        lines.append("ТЕПЛОВАЯ КАРТА СТОПОВ:")
        for z, cnt in stops_above:
            lines.append(f"  ↑ Стопы шортов: ≈ {money(z)} (касаний: {cnt})")
        for z, cnt in stops_below:
            lines.append(f"  ↓ Стопы лонгов: ≈ {money(z)} (касаний: {cnt})")

    if vol_anom:
        lines.append("")
        lines.append("ОБЪЁМНЫЕ АНОМАЛИИ (уровни):")
        lines.append("  " + ", ".join(money(v) for v in vol_anom))

    lines.append("")
    lines.append("СЦЕНАРИИ:")
    if direction > 0:
        lines.append(f"  Рост: выше {money(resistance)} → цель ≈ {money(projected)}")
        lines.append(f"  Отмена: ниже {money(support)}")
    elif direction < 0:
        lines.append(f"  Падение: ниже {money(support)} → цель ≈ {money(projected)}")
        lines.append(f"  Отмена: выше {money(resistance)}")
    else:
        lines.append(f"  Боковик между {money(support)} и {money(resistance)}")

    if patterns:
        lines.append("")
        lines.append("Паттерны 15м: " + "; ".join(
            f"{p[0]} (сила {p[1]})" if p[2] != 0 else p[0] for p in patterns
        ))
    else:
        lines.append("")
        lines.append("Паттерны 15м: явных нет")

    lines += [
        "",
        f"Основания: 1ч {lab(t_1h)}, 4ч {lab(t_4h)}, 15м {lab(t_15m)}; "
        f"RSI {r:.0f}, Δ≈1ч {momentum*100:+.2f}%, объём {vol_1h:.2f} BTC ({vol_ratio:.1f}×)",
        f"ATR(15м): {a15:.1f} USDT",
    ]

    if trend_agreement >= 1:
        lines.append("✓ Все таймфреймы согласны — сигнал усилен.")
    elif trend_agreement <= -0.5:
        lines.append("⚠ Таймфреймы конфликтуют — сигнал ослаблен.")

    if low_volume:
        lines.append("")
        lines.append("⚠ Низкий объём — сигнал ослаблен.")
    if shock:
        lines.append("")
        lines.append("⚠ Резкое движение / аномальный объём — надёжность снижена.")

    lines += [
        "",
        "Данные: Toobit public API. Не гарантия и не торговая команда."
    ]

    return "\n".join(lines)


def main():
    print("Ариина v6.1 (Toobit public) запущена.")
    try:
        send_telegram(
            "АРИИНА v6.1 запущена.\n"
            "Источник: Toobit (публичные данные, без ключей)\n"
            "Анализ каждые 15 минут, отчёт каждые 30 минут.\n"
            "Паттерны: поглощения, молот, пинбары, 3 солдата/вороны, утренняя/вечерняя звезда, доджи."
        )
    except Exception as e:
        print("Стартовое сообщение не ушло:", e)

    last_send = 0

    while True:
        try:
            now = time.time()
            if now - last_send >= SEND_EVERY:
                report = make_report()
                send_telegram(report)
                last_send = now
                print(f"[{datetime.now(MSK):%H:%M}] Отчёт отправлен")
        except Exception as e:
            print("Ошибка:", e)
            try:
                send_telegram(f"⚠ Ариина: ошибка анализа\n{e}")
            except Exception:
                pass
        time.sleep(ANALYZE_EVERY)


if __name__ == "__main__":
    main()
