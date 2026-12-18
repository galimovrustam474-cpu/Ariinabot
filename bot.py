import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')
MSK = timezone(timedelta(hours=3))


def send(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError('Telegram secrets are missing')
    url = f'https://api.telegram.org/bot{TOKEN}/sendMessage'
    payload = urllib.parse.urlencode({'chat_id': CHAT_ID, 'text': message}).encode()
    request = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.load(response)
    if not result.get('ok'):
        raise RuntimeError('Telegram did not accept message')
    print('Telegram message sent successfully')


def fetch_candles():
    url = 'https://api.kraken.com/0/public/OHLC?pair=XBTUSDT&interval=5'
    request = urllib.request.Request(url, headers={'User-Agent': 'AriinaBTCBot/1.1'})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = json.load(response)
    if data.get('error'):
        raise RuntimeError(str(data['error']))
    result = data['result']
    key = next(k for k in result if k != 'last')
    now = datetime.now(timezone.utc).timestamp()
    candles = []
    for item in result[key]:
        t = int(item[0])
        if t + 300 <= now:
            candles.append({'t': t, 'o': float(item[1]), 'h': float(item[2]),
                            'l': float(item[3]), 'c': float(item[4]), 'v': float(item[6])})
    candles = sorted({item['t']: item for item in candles}.values(), key=lambda item: item['t'])
    if not candles:
        raise RuntimeError('No closed candles')
    if now - (candles[-1]['t'] + 300) > 600:
        raise RuntimeError('Candles are stale')
    for previous, current in zip(candles, candles[1:]):
        if current['t'] - previous['t'] != 300:
            raise RuntimeError('Missing 5m candles')
    return candles


def rsi14(candles):
    closes = [item['c'] for item in candles]
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(value, 0) for value in changes]
    losses = [max(-value, 0) for value in changes]
    gain = sum(gains[:14]) / 14
    loss = sum(losses[:14]) / 14
    for i in range(14, len(changes)):
        gain = (gain * 13 + gains[i]) / 14
        loss = (loss * 13 + losses[i]) / 14
    if gain == loss == 0:
        return 50.0
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def atr14(candles):
    true_ranges = []
    for i in range(1, len(candles)):
        item = candles[i]
        previous = candles[i - 1]['c']
        true_ranges.append(max(item['h'] - item['l'], abs(item['h'] - previous),
                               abs(item['l'] - previous)))
    atr = sum(true_ranges[:14]) / 14
    for value in true_ranges[14:]:
        atr = (atr * 13 + value) / 14
    return atr


def ema(values, period):
    result = sum(values[:period]) / period
    alpha = 2 / (period + 1)
    for value in values[period:]:
        result += alpha * (value - result)
    return result


def report(candles):
    now = datetime.now(MSK).strftime('%d.%m.%Y %H:%M')
    last = datetime.fromtimestamp(candles[-1]['t'] + 300, MSK).strftime('%d.%m %H:%M')
    header = f'BTC/USDT | {now} МСК\nKraken | свеча {last} МСК | {len(candles)} шт.'
    if len(candles) < 60:
        return header + '\nДанных недостаточно для полного анализа (нужно 60 свечей).\nУклон: НЕОПРЕДЕЛЁННО.'

    closes = [item['c'] for item in candles]
    price = closes[-1]
    change15 = (price / closes[-4] - 1) * 100
    change60 = (price / closes[-13] - 1) * 100
    last_hour = candles[-12:]
    last_four_hours = candles[-48:]
    high1 = max(item['h'] for item in last_hour)
    low1 = min(item['l'] for item in last_hour)
    high4 = max(item['h'] for item in last_four_hours)
    low4 = min(item['l'] for item in last_four_hours)
    rsi = rsi14(candles)
    atr = atr14(candles)
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    volume1 = sum(item['v'] for item in last_hour)
    prior_volume = sum(item['v'] for item in candles[-24:-12])
    volume_ratio = volume1 / prior_volume if prior_volume > 0 else None

    # Transparent, descriptive indicator tally; not a calibrated probability.
    score = 0
    reasons = []
    if change60 > 0.1:
        score += 1
        reasons.append('цена за час растёт')
    elif change60 < -0.1:
        score -= 1
        reasons.append('цена за час снижается')
    if fast > slow:
        score += 1
        reasons.append('EMA12 выше EMA26')
    elif fast < slow:
        score -= 1
        reasons.append('EMA12 ниже EMA26')
    if rsi >= 55:
        score += 1
        reasons.append('RSI выше 55')
    elif rsi <= 45:
        score -= 1
        reasons.append('RSI ниже 45')
    if change15 > 0.05:
        score += 1
        reasons.append('последние 15 минут растут')
    elif change15 < -0.05:
        score -= 1
        reasons.append('последние 15 минут снижаются')

    # No forced direction when indicators are tied or price is unusually flat.
    if score >= 2:
        bias = 'ВВЕРХ'
        target = max(price, high1) + atr * 0.75
        confirm = high1
        cancel = low1
        condition = f'Подтверждение: закрытие 5м выше {confirm:,.0f}; отмена ниже {cancel:,.0f}.'
        goal = f'Ориентир при подтверждении: {target:,.0f} USDT.'
        alternative = 'Альтернатива: уход ниже поддержки меняет уклон.'
    elif score <= -2:
        bias = 'ВНИЗ'
        target = min(price, low1) - atr * 0.75
        confirm = low1
        cancel = high1
        condition = f'Подтверждение: закрытие 5м ниже {confirm:,.0f}; отмена выше {cancel:,.0f}.'
        goal = f'Ориентир при подтверждении: {target:,.0f} USDT.'
        alternative = 'Альтернатива: возврат выше сопротивления меняет уклон.'
    else:
        bias = 'БОКОВИК' if abs(change60) < 0.35 and abs(fast - slow) < atr * 0.5 else 'НЕОПРЕДЕЛЁННО'
        goal = f'Ближайший наблюдаемый диапазон: {low1:,.0f}–{high1:,.0f} USDT.'
        condition = f'Выход: закрытие 5м выше {high1:,.0f} или ниже {low1:,.0f}.'
        alternative = 'Альтернатива: устойчивый пробой границы диапазона.'

    strength = 'умеренная' if abs(score) >= 3 else 'низкая'
    reason_text = '; '.join(reasons[:4]) if reasons else 'сигналы не дают перевеса'
    vol_text = f'{volume1:.3f} BTC'
    if volume_ratio is not None:
        vol_text += f' ({volume_ratio:.2f}× прошлого часа)'
    lines = [
        header,
        f'Цена: {price:,.2f} USDT | 15м {change15:+.2f}% | 1ч {change60:+.2f}%',
        f'ОСНОВНОЙ УКЛОН: {bias} | сила сигналов: {strength}',
        goal,
        f'Основания: {reason_text}.',
        condition,
        alternative,
        f'1ч {low1:,.0f}–{high1:,.0f} | 4ч {low4:,.0f}–{high4:,.0f}',
        f'RSI14 {rsi:.1f} | ATR14 {atr:.1f} | объём 1ч {vol_text}',
        'Условный сценарий, не гарантия и не торговая команда.'
    ]
    return '\n'.join(lines)


def main():
    try:
        candles = fetch_candles()
        message = report(candles)
        print('Kraken data validated')
    except Exception as error:
        print('Market data error:', str(error))
        message = ('Ариинa BTC: данные Kraken не подтверждены.\n'
                   f'Причина: {type(error).__name__}: {error}\n'
                   'Анализ не формируется.')
    send(message)


if __name__ == '__main__':
    main()
