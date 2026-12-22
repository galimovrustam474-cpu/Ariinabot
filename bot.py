import time
import requests
import os
from datetime import datetime

# ==================== НАСТРОЙКИ ====================
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

SYMBOL = "BTCUSDT"
INTERVAL = "15m"
CHECK_EVERY = 1800   # каждые 30 минут анализ

HISTORY_FILE = "arina_signals_history.txt"
KEYS_FILE = "keys.txt"

# ==================== ЧТЕНИЕ КЛЮЧА ====================
def load_key():
    try:
        with open(KEYS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("TOOBIT_API_KEY="):
                    return line.strip().split("=", 1)[1]
    except:
        pass
    return None

TOOBIT_API_KEY = load_key()

# ==================== TELEGRAM ====================
def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Нет TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        print("Ошибка Telegram:", e)

# ==================== ДАННЫЕ ====================
def get_klines(limit=120):
    url = "https://api.binance.com/api/v3/klines"
    params = {"symbol": SYMBOL, "interval": INTERVAL, "limit": limit}
    try:
        r = requests.get(url, params=params, timeout=10)
        return r.json()
    except:
        return []

# ==================== ИНДИКАТОРЫ ====================
def calculate_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i-1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def average_volume(volumes, lookback=20):
    if len(volumes) < lookback:
        return sum(volumes) / len(volumes) if volumes else 1
    return sum(volumes[-lookback:-1]) / (lookback - 1)

# ==================== ПАТТЕРНЫ ====================
def detect_patterns(klines):
    if len(klines) < 5:
        return []
    patterns = []
    c = klines[-1]
    p = klines[-2]
    o, h, l, close = float(c[1]), float(c[2]), float(c[3]), float(c[4])
    po, ph, pl, pc = float(p[1]), float(p[2]), float(p[3]), float(p[4])
    body = abs(close - o)
    upper = h - max(o, close)
    lower = min(o, close) - l
    avg_body = sum(abs(float(k[4]) - float(k[1])) for k in klines[-10:]) / 10

    # Молот / перевёрнутый молот
    if lower > body * 2 and upper < body * 0.5 and body > 0:
        patterns.append("Молот")
    if upper > body * 2 and lower < body * 0.5 and body > 0:
        patterns.append("Перевёрнутый молот")

    # Поглощение
    if close > o and pc < po and close > po and o < pc:
        patterns.append("Бычье поглощение")
    if close < o and pc > po and close < po and o > pc:
        patterns.append("Медвежье поглощение")

    # Пинбар
    if upper > body * 2.5 and lower < body:
        patterns.append("Медвежий пинбар")
    if lower > body * 2.5 and upper < body:
        patterns.append("Бычий пинбар")

    return patterns

# ==================== ЗОНЫ СТОПОВ (приближённо) ====================
def stop_zones(klines):
    if len(klines) < 30:
        return None, None
    highs = [float(k[2]) for k in klines[-30:]]
    lows = [float(k[3]) for k in klines[-30:]]
    # Простые кластеры: недавние экстремумы
    resistance = max(highs)
    support = min(lows)
    return support, resistance

# ==================== АНАЛИЗ ====================
def analyze():
    klines = get_klines()
    if not klines or len(klines) < 40:
        return None

    closes = [float(k[4]) for k in klines]
    volumes = [float(k[5]) for k in klines]
    price = closes[-1]
    rsi = calculate_rsi(closes)
    avg_vol = average_volume(volumes)
    last_vol = volumes[-1]
    vol_ratio = last_vol / avg_vol if avg_vol > 0 else 1

    patterns = detect_patterns(klines)
    support, resistance = stop_zones(klines)

    near_resistance = resistance and abs(price - resistance) / price < 0.008
    near_support = support and abs(price - support) / price < 0.008

    direction = "БОКОВИК"
    strength = "низкая"
    reason = []

    # Мягкие условия + паттерны
    bullish_patterns = any(p in patterns for p in ["Молот", "Бычье поглощение", "Бычий пинбар"])
    bearish_patterns = any(p in patterns for p in ["Перевёрнутый молот", "Медвежье поглощение", "Медвежий пинбар"])

    if (rsi < 40 and near_support) or bullish_patterns:
        direction = "ВВЕРХ"
        strength = "средняя" if (vol_ratio > 1.5 or bullish_patterns) else "низкая"
        reason.append(f"RSI {rsi:.0f}, поддержка \~{support:.0f}" if support else f"RSI {rsi:.0f}")
        if patterns:
            reason.append(", ".join(patterns))
    elif (rsi > 60 and near_resistance) or bearish_patterns:
        direction = "ВНИЗ"
        strength = "средняя" if (vol_ratio > 1.5 or bearish_patterns) else "низкая"
        reason.append(f"RSI {rsi:.0f}, сопротивление \~{resistance:.0f}" if resistance else f"RSI {rsi:.0f}")
        if patterns:
            reason.append(", ".join(patterns))
    elif vol_ratio > 2.0 and abs(closes[-1] - closes[-2]) / closes[-2] > 0.004:
        direction = "ВВЕРХ" if closes[-1] > closes[-2] else "ВНИЗ"
        strength = "средняя"
        reason.append(f"Импульс объёма {vol_ratio:.1f}x")

    return {
        "price": price,
        "rsi": rsi,
        "vol_ratio": vol_ratio,
        "direction": direction,
        "strength": strength,
        "reason": "; ".join(reason) if reason else "нет сильных совпадений",
        "patterns": patterns,
        "support": support,
        "resistance": resistance,
        "time": datetime.now().strftime("%d.%m %H:%M МСК")
    }

# ==================== ИСТОРИЯ ====================
def save_history(data):
    pats = ",".join(data["patterns"]) if data["patterns"] else "-"
    line = f"{data['time']} | {data['price']:.0f} | {data['direction']} ({data['strength']}) | RSI {data['rsi']:.0f} | Vol {data['vol_ratio']:.1f}x | {pats} | {data['reason']}\n"
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(line)

# ==================== ЗАПУСК ====================
def main():
    key_status = "ключ Toobit загружен" if TOOBIT_API_KEY else "ключ Toobit не найден"
    send_telegram(f"АРИИНА запущена.\n{key_status}\nНачинаю мониторинг BTC 15м.")
    print("Бот запущен.")

    last_direction = None
    last_signal_time = 0

    while True:
        try:
            data = analyze()
            if not data:
                time.sleep(60)
                continue

            save_history(data)
            now = time.time()

            if data["direction"] != "БОКОВИК":
                if data["direction"] != last_direction or (now - last_signal_time) > 3600:
                    zones = ""
                    if data["support"]:
                        zones += f"Поддержка: {data['support']:.0f}\n"
                    if data["resistance"]:
                        zones += f"Сопротивление: {data['resistance']:.0f}\n"
                    pats = ", ".join(data["patterns"]) if data["patterns"] else "нет"
                    msg = (
                        f"<b>АРИИНА | BTC/USDT</b>\n"
                        f"{data['time']}\n"
                        f"Цена: <b>{data['price']:.0f}</b>\n"
                        f"Направление: <b>{data['direction']}</b> | сила: {data['strength']}\n"
                        f"RSI: {data['rsi']:.0f} | Объём: {data['vol_ratio']:.1f}x\n"
                        f"Паттерны: {pats}\n"
                        f"{zones}"
                        f"Основание: {data['reason']}\n"
                        f"<i>Не гарантия. Только анализ.</i>"
                    )
                    send_telegram(msg)
                    last_direction = data["direction"]
                    last_signal_time = now
                    print("Сигнал:", data["direction"])

            elif last_direction not in (None, "БОКОВИК"):
                send_telegram(f"АРИИНА: вернулись в боковик. Цена {data['price']:.0f}")
                last_direction = "БОКОВИК"

        except Exception as e:
            print("Ошибка:", e)

        time.sleep(CHECK_EVERY)

if __name__ == "__main__":
    main()
