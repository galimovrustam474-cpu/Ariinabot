
import os
import json
import math
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
MSK = timezone(timedelta(hours=3))
API = "https://api.toobit.com"

MARKETS = [
    ("БИТКОИН", "BTCUSDT"),
    ("ЗОЛОТО", "XAUUSDT"),
    ("НЕФТЬ BRENT", "OILBRENTUSDT"),
]


def get_json(path, params=None):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": "AriinaMarketBot/2.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def send(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets are missing")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.load(response)

    if not result.get("ok"):
        raise RuntimeError("Telegram rejected message")

    print("Telegram message sent")


def available_symbols():
    data = get_json("/api/v1/exchangeInfo")
    items = data.get("symbols", []) + data.get("contracts", [])
    found = set()
    for item in items:
        for key in ("symbol", "symbolName", "name"):
            value = item.get(key)
            if isinstance(value, str):
                found.add(value.upper())
    return found


def candles(symbol, interval, count=100):
    seconds = {
        "5m": 300,
        "1h": 3600,
        "1d": 86400
    }[interval]

    now = int(datetime.now(timezone.utc).timestamp())

    data = get_json("/quote/v1/klines", {
        "symbol": symbol,
        "interval": interval,
        "startTime": (now - seconds * (count + 20)) * 1000,
        "endTime": now * 1000,
        "limit": min(count + 20, 1000)
    })

    if not isinstance(data, list):
        raise RuntimeError("Unexpected candle response")

    result = []
    for x in data:
        if not isinstance(x, list) or len(x) < 6:
            continue

        t = int(x[0]) // 1000
        if t + seconds > now:
            continue

        item = {
            "t": t,
            "o": float(x[1]),
            "h": float(x[2]),
            "l": float(x[3]),
            "c": float(x[4]),
            "v": float(x[5])
        }

        if not all(math.isfinite(item[k]) for k in ("o", "h", "l", "c", "v")):
            continue
        if min(item["o"], item["h"], item["l"], item["c"]) <= 0:
            continue
        if item["l"] > min(item["o"], item["c"]):
            continue
        if item["h"] < max(item["o"], item["c"]):
            continue

        result.append(item)

    result = sorted(
        {x["t"]: x for x in result}.values(),
        key=lambda x: x["t"]
    )[-count:]

    if len(result) < 35:
        raise RuntimeError(f"Not enough {interval} candles")

    gaps = [
        b["t"] - a["t"]
        for a, b in zip(result, result[1:])
    ]

    if any(g != seconds for g in gaps):
        raise RuntimeError(f"Gaps in {interval} candles")

    age = now - (result[-1]["t"] + seconds)

    if age > (72 * 3600 if interval != "1d" else 5 * 86400):
        raise RuntimeError(f"Stale {interval} candles")

    return result


def ema(values, period):
    if len(values) < period:
        raise ValueError("Not enough EMA data")

    value = sum(values[:period]) / period
    alpha = 2 / (period + 1)

    for price in values[period:]:
        value += alpha * (price - value)

    return value


def rsi(values, period=14):
    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    gain = sum(gains[:period]) / period
    loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        gain = (gain * (period - 1) + gains[i]) / period
        loss = (loss * (period - 1) + losses[i]) / period

    if gain == loss == 0:
        return 50.0
    if loss == 0:
        return 100.0

    return 100 - 100 / (1 + gain / loss)


def atr(items, period=14):
    ranges = []

    for i in range(1, len(items)):
        x = items[i]
        previous = items[i - 1]["c"]
        ranges.append(max(
            x["h"] - x["l"],
            abs(x["h"] - previous),
            abs(x["l"] - previous)
        ))

    value = sum(ranges[:period]) / period

    for x in ranges[period:]:
        value = (value * (period - 1) + x) / period

    return value


def direction(items):
    closes = [x["c"] for x in items]
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    momentum = closes[-1] - closes[-5]

    score = 0
    score += 1 if fast > slow else -1 if fast < slow else 0
    score += 1 if momentum > 0 else -1 if momentum < 0 else 0

    if score >= 2:
        return "ВВЕРХ"
    if score <= -2:
        return "ВНИЗ"
    return "БОКОВИК / СМЕШАННО"


def aggregate_4h(items):
    groups = {}

    for item in items:
        start = item["t"] // 14400 * 14400
        groups.setdefault(start, []).append(item)

    result = []

    for start, group in sorted(groups.items()):
        if len(group) != 4:
            continue
        if [x["t"] for x in group] != [
            start + i * 3600 for i in range(4)
        ]:
            continue

        result.append({
            "t": start,
            "o": group[0]["o"],
            "h": max(x["h"] for x in group),
            "l": min(x["l"] for x in group),
            "c": group[-1]["c"],
            "v": sum(x["v"] for x in group)
        })

    return result


def analyze(name, symbol):
    m5 = candles(symbol, "5m", 100)
    h1 = candles(symbol, "1h", 180)
    d1 = candles(symbol, "1d", 100)
    h4 = aggregate_4h(h1)

    if len(h4) < 35:
        raise RuntimeError("Not enough complete 4h candles")

    price = m5[-1]["c"]

    trend_d = direction(d1)
    trend_4 = direction(h4)
    trend_1 = direction(h1)
    trend_5 = direction(m5)

    closes = [x["c"] for x in m5]
    momentum = rsi(closes)
    volatility = atr(m5)

    support = min(x["l"] for x in m5[-24:])
    resistance = max(x["h"] for x in m5[-24:])

    if volatility <= 0 or resistance <= support:
        raise RuntimeError("Invalid market range")

    score = 0
    reasons = []

    for label, trend, weight in [
        ("день", trend_d, 3),
        ("4 часа", trend_4, 3),
        ("1 час", trend_1, 2),
        ("5 минут", trend_5, 1)
    ]:
        if trend == "ВВЕРХ":
            score += weight
            reasons.append(label + ": рост")
        elif trend == "ВНИЗ":
            score -= weight
            reasons.append(label + ": снижение")

    if momentum >= 55:
        score += 1
        reasons.append("RSI поддерживает рост")
    elif momentum <= 45:
        score -= 1
        reasons.append("RSI поддерживает снижение")

    if score >= 4:
        bias = "РОСТ"
    elif score <= -4:
        bias = "ПАДЕНИЕ"
    else:
        bias = "БОКОВИК / НЕОПРЕДЕЛЁННО"

    up_target = resistance + volatility
    down_target = max(0, support - volatility)

    now = datetime.now(MSK).strftime("%d.%m.%Y %H:%M")
    candle_time = datetime.fromtimestamp(
        m5[-1]["t"] + 300, MSK
    ).strftime("%d.%m %H:%M")

    return "\n".join([
        f"📊 ИЗАУРА | {name}",
        f"{now} МСК | Toobit | {symbol}",
        f"Последняя закрытая 5м свеча: {candle_time}",
        f"Цена: {price:,.2f} USDT",
        "",
        "НАПРАВЛЕНИЕ:",
        f"1 день: {trend_d}",
        f"4 часа: {trend_4}",
        f"1 час: {trend_1}",
        f"5 минут: {trend_5}",
        "",
        f"ОСНОВНОЙ СЦЕНАРИЙ: {bias}",
        f"Баланс индикаторов: {score:+d}",
        "Причины: " + "; ".join(reasons),
        "",
        "ТРИ СЦЕНАРИЯ:",
        f"📈 Рост: закрепление 5м выше {resistance:,.2f}",
        f"Цель роста: {up_target:,.2f} USDT",
        f"📉 Падение: закрепление 5м ниже {support:,.2f}",
        f"Цель снижения: {down_target:,.2f} USDT",
        f"↔️ Боковик: {support:,.2f}–{resistance:,.2f} USDT",
        "",
        f"Поддержка: {support:,.2f}",
        f"Сопротивление: {resistance:,.2f}",
        f"RSI14: {momentum:.1f}",
        f"ATR14: {volatility:.2f}",
        "",
        "Оценка по индикаторам, не вероятность.",
        "Не гарантия и не торговая команда."
    ])


def main():
    try:
        symbols = available_symbols()
    except Exception as error:
        print("Exchange information error:", error)
        send(
            "ИЗАУРА: не удалось проверить список "
            "инструментов Toobit. Анализ не сформирован.\n"
            f"Ошибка: {type(error).__name__}: {error}"
        )
        return

    for name, symbol in MARKETS:
        try:
            if symbol not in symbols:
                message = (
                    f"ИЗАУРА | {name}\n"
                    f"Инструмент {symbol} не подтверждён "
                    "в списке Toobit.\n"
                    "Анализ не сформирован."
                )
            else:
                message = analyze(name, symbol)

            send(message)

        except Exception as error:
            print(name, type(error).__name__, str(error))
            send(
                f"ИЗАУРА | {name}\n"
                "Данные не подтверждены.\n"
                f"Причина: {type(error).__name__}: {error}\n"
                "Прогноз не формируется."
            )


if __name__ == "__main__":
    main()

