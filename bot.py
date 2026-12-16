
import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
MSK = timezone(timedelta(hours=3))


def send(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets are missing")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(request, timeout=20) as r:
        result = json.load(r)

    if not result.get("ok"):
        raise RuntimeError("Telegram did not accept message")
    print("Telegram message sent successfully")


def fetch_candles():
    url = (
        "https://api.kraken.com/0/public/OHLC"
        "?pair=XBTUSDT&interval=5"
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "AriinaBTCBot/1.0"}
    )
    with urllib.request.urlopen(request, timeout=20) as r:
        data = json.load(r)

    if data.get("error"):
        raise RuntimeError(str(data["error"]))

    result = data["result"]
    key = next(k for k in result if k != "last")
    raw = result[key]

    # Kraken includes the currently forming candle.
    # Exclude it and verify closed candle timestamps.
    now = datetime.now(timezone.utc).timestamp()
    candles = []
    for c in raw:
        t = int(c[0])
        if t + 300 <= now:
            candles.append({
                "t": t,
                "o": float(c[1]),
                "h": float(c[2]),
                "l": float(c[3]),
                "c": float(c[4]),
                "v": float(c[6])
            })

    candles.sort(key=lambda c: c["t"])
    candles = list({c["t"]: c for c in candles}.values())
    candles.sort(key=lambda c: c["t"])

    if not candles:
        raise RuntimeError("No closed candles")

    if now - (candles[-1]["t"] + 300) > 600:
        raise RuntimeError("Candles are stale")

    for a, b in zip(candles, candles[1:]):
        if b["t"] - a["t"] != 300:
            raise RuntimeError("Missing 5m candles")

    return candles


def rsi14(c):
    closes = [x["c"] for x in c]
    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    gain = sum(gains[:14]) / 14
    loss = sum(losses[:14]) / 14

    for i in range(14, len(changes)):
        gain = (gain * 13 + gains[i]) / 14
        loss = (loss * 13 + losses[i]) / 14

    if gain == 0 and loss == 0:
        return 50.0
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def atr14(c):
    tr = []
    for i in range(1, len(c)):
        x = c[i]
        prev = c[i - 1]["c"]
        tr.append(max(
            x["h"] - x["l"],
            abs(x["h"] - prev),
            abs(x["l"] - prev)
        ))

    atr = sum(tr[:14]) / 14
    for value in tr[14:]:
        atr = (atr * 13 + value) / 14
    return atr


def report(c):
    now = datetime.now(MSK).strftime("%d.%m.%Y %H:%M")
    last = datetime.fromtimestamp(
        c[-1]["t"] + 300, MSK
    ).strftime("%H:%M")

    header = (
        f"BTC/USDT | {now} МСК\n"
        f"Kraken | свеча закрыта {last} МСК\n"
        f"Закрытых 5m свечей: {len(c)}"
    )

    if len(c) < 13:
        return header + "\nНедостаточно данных. Уклон неопределённый."

    price = c[-1]["c"]
    change15 = (price / c[-4]["c"] - 1) * 100
    lines = [
        header,
        f"Цена: {price:,.2f} USDT",
        f"15м: {change15:+.2f}%"
    ]

    if len(c) < 60:
        return "\n".join(lines + [
            "Ограниченный обзор: меньше 60 свечей.",
            "Уклон: неопределённый."
        ])

    change60 = (price / c[-13]["c"] - 1) * 100
    h1 = c[-12:]
    h4 = c[-48:]
    high1 = max(x["h"] for x in h1)
    low1 = min(x["l"] for x in h1)
    high4 = max(x["h"] for x in h4)
    low4 = min(x["l"] for x in h4)
    volume = sum(x["v"] for x in h1)
    rsi = rsi14(c)
    atr = atr14(c)

    if change60 > 0 and rsi > 55:
        bias = "вверх"
    elif change60 < 0 and rsi < 45:
        bias = "вниз"
    else:
        bias = "боковик"

    lines = [
        f"BTC/USDT | {now} МСК",
        f"Уклон на час: {bias}",
        f"Kraken | свеча {last} МСК | {len(c)} шт.",
        f"Цена: {price:,.2f} USDT",
        f"15м {change15:+.2f}% | 1ч {change60:+.2f}%",
        f"1ч: {low1:,.0f}–{high1:,.0f}",
        f"4ч: {low4:,.0f}–{high4:,.0f}",
        f"RSI14 {rsi:.1f} | ATR14 {atr:.1f}",
        f"Объём 1ч: {volume:.3f} BTC",
        f"Вверх: закрытие 5м выше {high1:,.0f}; отмена ниже {low1:,.0f}.",
        f"Вниз: закрытие 5м ниже {low1:,.0f}; отмена выше {high1:,.0f}.",
        "Сценарии условные, не гарантия."
    ]
    return "\n".join(lines)


def main():
    try:
        candles = fetch_candles()
        message = report(candles)
        print("Kraken data validated")
    except Exception as error:
        print("Market data error:", str(error))
        message = (
            "Ариинa BTC: данные Kraken не подтверждены.\n"
            f"Причина: {type(error).__name__}: {error}\n"
            "Торговый сигнал не формируется."
        )

    send(message)


if __name__ == "__main__":
    main()

