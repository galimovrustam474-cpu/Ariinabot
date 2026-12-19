
import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
MSK = timezone(timedelta(hours=3))
INTERVALS = {"1D": 1440, "4H": 240, "1H": 60, "5M": 5}


def fetch_candles(minutes):
    url = f"https://api.kraken.com/0/public/OHLC?pair=XBTUSDT&interval={minutes}"
    req = urllib.request.Request(url, headers={"User-Agent": "AriinaBTCBot/2.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        data = json.load(response)
    if data.get("error"):
        raise RuntimeError(f"Kraken {minutes}m: {data['error']}")
    result = data["result"]
    key = next(k for k in result if k != "last")
    now = datetime.now(timezone.utc).timestamp()
    duration = minutes * 60
    candles = []
    for row in result[key]:
        t = int(row[0])
        if t + duration <= now:
            candles.append({"t": t, "o": float(row[1]), "h": float(row[2]),
                            "l": float(row[3]), "c": float(row[4]), "v": float(row[6])})
    candles = sorted({c["t"]: c for c in candles}.values(), key=lambda c: c["t"])
    if len(candles) < 60:
        raise RuntimeError(f"{minutes}m: only {len(candles)} closed candles")
    if now - (candles[-1]["t"] + duration) > duration + 300:
        raise RuntimeError(f"{minutes}m: stale candles")
    if any(b["t"] - a["t"] != duration for a, b in zip(candles, candles[1:])):
        raise RuntimeError(f"{minutes}m: missing candles")
    return candles


def ema(values, period):
    if len(values) < period:
        raise ValueError("Not enough data for EMA")
    value = sum(values[:period]) / period
    alpha = 2 / (period + 1)
    for price in values[period:]:
        value += alpha * (price - value)
    return value


def rsi14(candles):
    closes = [c["c"] for c in candles]
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(0, x) for x in changes]
    losses = [max(0, -x) for x in changes]
    avg_gain = sum(gains[:14]) / 14
    avg_loss = sum(losses[:14]) / 14
    for gain, loss in zip(gains[14:], losses[14:]):
        avg_gain = (13 * avg_gain + gain) / 14
        avg_loss = (13 * avg_loss + loss) / 14
    if avg_gain == avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def atr14(candles):
    ranges = []
    for prev, current in zip(candles, candles[1:]):
        ranges.append(max(current["h"] - current["l"],
                          abs(current["h"] - prev["c"]),
                          abs(current["l"] - prev["c"])))
    value = sum(ranges[:14]) / 14
    for x in ranges[14:]:
        value = (13 * value + x) / 14
    return value


def trend(candles):
    closes = [c["c"] for c in candles]
    fast, slow = ema(closes, 12), ema(closes, 26)
    rsi = rsi14(candles)
    # A descriptive tally, not a statistical forecast probability.
    score = (1 if fast > slow else -1 if fast < slow else 0)
    score += (1 if rsi >= 55 else -1 if rsi <= 45 else 0)
    score += (1 if closes[-1] > closes[-4] else -1 if closes[-1] < closes[-4] else 0)
    direction = "РОСТ" if score >= 2 else "ПАДЕНИЕ" if score <= -2 else "БОКОВИК"
    return direction, score, rsi


def report(markets):
    now = datetime.now(MSK).strftime("%d.%m.%Y %H:%M")
    directions = {name: trend(candles) for name, candles in markets.items()}
    short = markets["5M"]
    price = short[-1]["c"]
    volatility = atr14(short)
    # Recent, observed 1h support/resistance; targets are conditional heuristics.
    hour = short[-12:]
    support = min(c["l"] for c in hour)
    resistance = max(c["h"] for c in hour)
    # 30m and 60m scales based on 5m ATR; not calibrated probabilities.
    up30 = max(price, resistance) + volatility * 1.0
    down30 = min(price, support) - volatility * 1.0
    up60 = max(price, resistance) + volatility * 1.8
    down60 = min(price, support) - volatility * 1.8
    s5 = directions["5M"][1]
    s1 = directions["1H"][1]
    s4 = directions["4H"][1]
    # Short-term signal has the most weight for a 30m forecast.
    combined = 2 * s5 + s1 + (1 if s4 > 0 else -1 if s4 < 0 else 0)
    if combined >= 3:
        main = "РОСТ"
        why = "краткосрочные индикаторы преимущественно направлены вверх"
    elif combined <= -3:
        main = "ПАДЕНИЕ"
        why = "краткосрочные индикаторы преимущественно направлены вниз"
    else:
        main = "БОКОВИК / НЕТ ПЕРЕВЕСА"
        why = "краткосрочные индикаторы противоречат друг другу"
    closed = datetime.fromtimestamp(short[-1]["t"] + 300, MSK).strftime("%H:%M")
    lines = [
        f"ИЗАУРА | BTC/USDT | {now} МСК",
        f"Kraken | последняя закрытая 5м свеча: {closed} МСК",
        f"Цена закрытия: {price:,.2f} USDT",
        "Тренды: " + " | ".join(
            f"{name} {directions[name][0]}" for name in ("1D", "4H", "1H", "5M")),
        f"ОСНОВНОЙ СЦЕНАРИЙ НА 30 МИН: {main}",
        f"Причина: {why}.",
        f"Рост: при закреплении выше {resistance:,.0f} → ориентир {up30:,.0f}.",
        f"Падение: при закреплении ниже {support:,.0f} → ориентир {down30:,.0f}.",
        f"Боковик: между {support:,.0f} и {resistance:,.0f}.",
        f"Ориентиры на 60 мин при пробое: вверх {up60:,.0f}, вниз {down60:,.0f}.",
        f"RSI 5м: {directions['5M'][2]:.1f} | ATR 5м: {volatility:.1f}",
        "Это условные технические сценарии, не гарантия движения и не торговый сигнал.",
    ]
    return "\n".join(lines)


def send(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets are missing")
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode()
    req = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.load(response)
    if not result.get("ok"):
        raise RuntimeError("Telegram rejected message")
    print("Telegram message sent")


def main():
    try:
        markets = {name: fetch_candles(minutes) for name, minutes in INTERVALS.items()}
        message = report(markets)
        print(message)
    except Exception as error:
        print(f"Market data error: {type(error).__name__}: {error}")
        message = ("Изаура BTC: анализ не сформирован.\n"
                   f"Ошибка данных: {type(error).__name__}: {error}")
    if os.getenv("DRY_RUN", "0") != "1":
        send(message)


if __name__ == "__main__":
    main()
