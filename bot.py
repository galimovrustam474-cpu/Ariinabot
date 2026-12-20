
"""Ariina BTC: forecast for the NEXT 60 minutes.
Python standard library only.
Environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: BOT_DRY_RUN=1, BOT_PAIR=XBTUSDT.
Forecast is a statistical scenario, not a guarantee.
"""

import csv
import json
import tempfile
from pathlib import Path
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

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
    body = (
        urllib.parse.urlencode(data).encode()
        if data else None
    )
    req = urllib.request.Request(
        url,
        data=body,
        headers={"User-Agent": "AriinaBTC/3.0"}
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.load(response)


def candles(interval, minimum):
    url = (
        "https://api.kraken.com/0/public/OHLC?"
        + urllib.parse.urlencode({
            "pair": PAIR,
            "interval": interval
        })
    )
    response = get_json(url)

    if response.get("error"):
        raise RuntimeError(
            f"Kraken {interval}m: {response['error']}"
        )

    result = response["result"]
    key = next(k for k in result if k != "last")
    now = time.time()
    rows = {}

    for x in result[key]:
        t = int(x[0])

        if t + interval * 60 > now:
            continue

        row = dict(
            t=t,
            o=float(x[1]),
            h=float(x[2]),
            l=float(x[3]),
            c=float(x[4]),
            v=float(x[6])
        )

        if not all(
            math.isfinite(row[k])
            for k in ("o", "h", "l", "c", "v")
        ):
            continue

        if (
            row["l"] <= 0
            or row["h"] < row["l"]
            or row["v"] < 0
        ):
            continue

        if not (
            row["l"] <= row["o"] <= row["h"]
            and row["l"] <= row["c"] <= row["h"]
        ):
            continue

        rows[t] = row

    result = [rows[t] for t in sorted(rows)]

    if len(result) < minimum:
        raise RuntimeError(
            f"Недостаточно свечей {interval}м: {len(result)}"
        )

    recent = result[-minimum:]

    if any(
        b["t"] - a["t"] != interval * 60
        for a, b in zip(recent, recent[1:])
    ):
        raise RuntimeError(
            f"Пропуски свечей {interval}м"
        )

    if (
        now - (
            recent[-1]["t"] + interval * 60
        ) > interval * 120 + 60
    ):
        raise RuntimeError(
            f"Устаревшие свечи {interval}м"
        )

    return result


def ema(values, period):
    value = sum(values[:period]) / period
    k = 2 / (period + 1)

    for x in values[period:]:
        value += (x - value) * k

    return value


def atr(rows, period=14):
    tr = [
        max(
            b["h"] - b["l"],
            abs(b["h"] - a["c"]),
            abs(b["l"] - a["c"])
        )
        for a, b in zip(rows, rows[1:])
    ]

    value = sum(tr[:period]) / period

    for x in tr[period:]:
        value = (
            value * (period - 1) + x
        ) / period

    return value


def rsi(rows, period=14):
    closes = [x["c"] for x in rows]

    changes = [
        b - a
        for a, b in zip(closes, closes[1:])
    ]

    gains = sum(
        max(x, 0)
        for x in changes[:period]
    ) / period

    losses = sum(
        max(-x, 0)
        for x in changes[:period]
    ) / period

    for x in changes[period:]:
        gains = (
            gains * (period - 1) + max(x, 0)
        ) / period

        losses = (
            losses * (period - 1) + max(-x, 0)
        ) / period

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

    band = max(
        atr(rows) * 0.12,
        closes[-1] * 0.0002
    )

    if (
        fast - slow > band
        and closes[-1] > slow
    ):
        return 1

    if (
        slow - fast > band
        and closes[-1] < slow
    ):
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


def make_report(m5, h1, h4, d1):
    price = m5[-1]["c"]
    a5 = atr(m5)

    if a5 <= 0:
        raise RuntimeError(
            "ATR равен нулю: прогноз не рассчитывается"
        )

    trends = [
        trend(d1),
        trend(h4),
        trend(h1),
        trend(m5)
    ]

    weights = [2, 3, 3, 2]

    score = sum(
        x * w
        for x, w in zip(trends, weights)
    )

    momentum = price / m5[-13]["c"] - 1
    r = rsi(m5)

    if momentum > 0.002:
        score += 1
    elif momentum < -0.002:
        score -= 1

    if r >= 60:
        score += 1
    elif r <= 40:
        score -= 1

    if score >= 4:
        direction = 1
    elif score <= -4:
        direction = -1
    else:
        direction = 0

    move = max(
        a5 * math.sqrt(12),
        price * 0.0015
    )

    projected = (
        price
        + direction
        * move
        * min(abs(score) / 10, 1)
    )

    low = max(
        0,
        projected - 1.3 * move
    )

    high = projected + 1.3 * move

    recent = m5[-12:]

    volume = sum(
        x["v"] for x in recent
    )

    prev_volume = sum(
        x["v"] for x in m5[-24:-12]
    )

    volume_ratio = (
        volume / prev_volume
        if prev_volume > 0
        else None
    )

    shock = (
        abs(momentum) >= 0.015
        or (
            volume_ratio is not None
            and volume_ratio >= 4
        )
    )

    support = min(
        x["l"] for x in m5[-13:-1]
    )

    resistance = max(
        x["h"] for x in m5[-13:-1]
    )

    now = datetime.now(MSK)
    until = now + timedelta(hours=1)

    reasons = (
        f"1д {label(trends[0])}, "
        f"4ч {label(trends[1])}, "
        f"1ч {label(trends[2])}, "
        f"5м {label(trends[3])}; "
        f"RSI {r:.0f}, "
        f"изменение за час {momentum*100:+.2f}%"
    )

    text = [
        "АРИИНА | BTC/USDT",
        "ПРОГНОЗ НА СЛЕДУЮЩИЕ 60 МИНУТ",
        "",
        (
            f"Составлен: {now:%d.%m %H:%M} МСК "
            f"| до {until:%H:%M} МСК"
        ),
        (
            "Цена последней закрытой свечи: "
            f"{money(price)} USDT"
        ),
        "",
        f"ОСНОВНОЙ ПРОГНОЗ: {label(direction)}",
        (
            "Ориентир через час: "
            f"{money(projected)} USDT"
        ),
        (
            "Расчётный диапазон: "
            f"{money(low)}–{money(high)} USDT"
        ),
        "",
        (
            f"Выше {money(resistance)}: "
            "сценарий роста."
        ),
        (
            f"Ниже {money(support)}: "
            "сценарий падения."
        ),
        (
            f"Между {money(support)} "
            f"и {money(resistance)}: "
            "сценарий боковика."
        ),
        "",
        f"Основания: {reasons}.",
        (
            f"Волатильность 5м ATR: {a5:.1f} USDT; "
            f"объём за час: {volume:.2f} BTC."
        )
    ]

    if shock:
        text.append(
            "ВНИМАНИЕ: резкое движение или "
            "всплеск объёма. Прогноз ненадёжен."
        )

    text.extend([
        "Новости не подключены.",
        "Вероятности не калиброваны.",
        (
            "Это расчётный сценарий, "
            "не гарантия и не команда на сделку."
        )
    ])

    prediction = {
        "bar_end": str(m5[-1]["t"] + 300),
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

    return "\n".join(text), prediction


def load_history():
    if not HISTORY_FILE.exists():
        return []

    with HISTORY_FILE.open(
        "r",
        encoding="utf-8",
        newline=""
    ) as f:
        reader = csv.DictReader(f)

        if reader.fieldnames != COLUMNS:
            raise RuntimeError(
                "Неверный формат истории прогнозов"
            )

        return list(reader)


def save_history(rows):
    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    fd, name = tempfile.mkstemp(
        prefix=".forecast_",
        dir=str(DATA_DIR)
    )

    try:
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
            newline=""
        ) as f:
            writer = csv.DictWriter(
                f,
                fieldnames=COLUMNS
            )

            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())

        os.replace(name, HISTORY_FILE)

    finally:
        if os.path.exists(name):
            os.unlink(name)


def evaluate(history, m5):
    close_by_end = {
        c["t"] + 300: c["c"]
        for c in m5
    }

    for row in history:
        if row["status"] != "pending":
            continue

        t0 = int(row["bar_end"])
        t1 = t0 + 3600

        if t1 not in close_by_end:
            if m5[-1]["t"] + 300 > t1:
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

        row["error_usdt"] = (
            f"{abs(actual - forecast):.2f}"
        )

        row["direction_correct"] = (
            "yes"
            if actual_direction == row["direction"]
            else "no"
        )

        row["status"] = "evaluated"


def stats(history):
    evaluated = [
        r for r in history
        if r["status"] == "evaluated"
    ]

    if not evaluated:
        return (
            "Проверка прогнозов: пока нет "
            "завершённых часовых прогнозов."
        )

    correct = sum(
        r["direction_correct"] == "yes"
        for r in evaluated
    )

    mean_error = sum(
        float(r["error_usdt"])
        for r in evaluated
    ) / len(evaluated)

    return (
        f"История: {correct}/{len(evaluated)} "
        "направлений совпали; "
        f"средняя ошибка цены {mean_error:.0f} USDT. "
        "Статистика прошлых прогнозов, "
        "не вероятность следующего."
    )


def main():
    m5 = candles(5, 60)
    h1 = candles(60, 40)
    h4 = candles(240, 40)
    d1 = candles(1440, 40)

    report, prediction = make_report(
        m5, h1, h4, d1
    )

    history = load_history()
    evaluate(history, m5)

    if any(
        row["slot"] == prediction["slot"]
        for row in history
    ):
        if not DRY_RUN:
            save_history(history)

        print(
            "Получасовой интервал уже обработан, "
            "дубль не отправлен"
        )
        return

    report += "\n" + stats(history)

    if DRY_RUN:
        print(report)
        print(
            "Тест: Telegram и история не изменены"
        )
        return

    if not TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Нужны TELEGRAM_BOT_TOKEN "
            "и TELEGRAM_CHAT_ID"
        )

    history.append(prediction)
    save_history(history)

    response = get_json(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        {
            "chat_id": CHAT_ID,
            "text": report
        }
    )

    if not response.get("ok"):
        raise RuntimeError(
            "Telegram не подтвердил отправку"
        )

    print(
        "Прогноз отправлен; журнал обновлён"
    )


if __name__ == "__main__":
    main()

