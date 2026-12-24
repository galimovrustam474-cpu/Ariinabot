"""Ariina BTC v7.2. Python standard library only.

Schedule ONE workflow every 15 minutes. Reports every 30 minutes.
Optional: BOT_DRY_RUN=1, BOT_DATA_DIR=., BOT_SYMBOL=BTCUSDT.
Requires TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID for sending.
IMPORTANT: BOT_DATA_DIR must be persistent across GitHub Actions runs for
reliable deduplication, cooldowns and forecast statistics. Otherwise run
in dry-run until persistent storage is configured.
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

MSK = timezone(timedelta(hours=3))
SYMBOL = os.getenv('BOT_SYMBOL', 'BTCUSDT')
TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '')
DRY_RUN = os.getenv('BOT_DRY_RUN', '') == '1'
DATA_DIR = Path(os.getenv('BOT_DATA_DIR', '.'))
STATE_PATH = DATA_DIR / 'ariina_state.json'
HISTORY_PATH = DATA_DIR / 'ariina_forecasts.csv'
FIELDS = ['bar_end', 'price', 'direction', 'target', 'cancel', 'regime',
          'price_30', 'price_60', 'correct_30', 'correct_60']


def fetch_json(url, payload=None):
    body = urllib.parse.urlencode(payload).encode() if payload is not None else None
    last = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, data=body,
                                             headers={'User-Agent': 'AriinaBTC/7.2'})
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except Exception as exc:
            last = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f'HTTP request failed: {type(last).__name__}')


def candles(interval='15m', minimum=100):
    seconds = {'15m': 900, '1h': 3600, '4h': 14400, '1d': 86400}[interval]
    url = 'https://api.toobit.com/quote/v1/klines?' + urllib.parse.urlencode(
        {'symbol': SYMBOL, 'interval': interval, 'limit': 200})
    data = fetch_json(url)
    if isinstance(data, dict):
        if data.get('code') not in (None, 0, '0', 200, '200'):
            raise RuntimeError(f'Toobit {interval}: API error')
        data = data.get('data') or data.get('result') or []
    if not isinstance(data, list):
        raise RuntimeError('Unexpected candle response')
    now = time.time()
    unique = {}
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            continue
        try:
            t = int(item[0]); t = t // 1000 if t > 10**12 else t
            row = {'t': t, 'o': float(item[1]), 'h': float(item[2]),
                   'l': float(item[3]), 'c': float(item[4]), 'v': float(item[5])}
        except (ValueError, TypeError, OverflowError):
            continue
        if t % seconds or t + seconds > now:
            continue
        if not all(math.isfinite(row[k]) for k in ('o', 'h', 'l', 'c', 'v')):
            continue
        if row['l'] <= 0 or row['v'] < 0 or row['h'] < row['l']:
            continue
        if not (row['l'] <= row['o'] <= row['h'] and row['l'] <= row['c'] <= row['h']):
            continue
        unique[t] = row
    result = [unique[t] for t in sorted(unique)]
    if len(result) < minimum:
        raise RuntimeError(f'Need {minimum} closed {interval} candles, got {len(result)}')
    recent = result[-minimum:]
    if any(b['t'] - a['t'] != seconds for a, b in zip(recent, recent[1:])):
        raise RuntimeError(f'Gaps in {interval} candles')
    if now - (recent[-1]['t'] + seconds) > seconds + 300:
        raise RuntimeError(f'Stale {interval} candles')
    return result


def ema(values, n):
    result = sum(values[:n]) / n
    k = 2 / (n + 1)
    for value in values[n:]:
        result += k * (value - result)
    return result


def atr(rows, n=14):
    tr = [max(b['h'] - b['l'], abs(b['h'] - a['c']), abs(b['l'] - a['c']))
          for a, b in zip(rows, rows[1:])]
    result = sum(tr[:n]) / n
    for x in tr[n:]:
        result = (result * (n - 1) + x) / n
    return result


def rsi(values, n=14):
    changes = [b - a for a, b in zip(values, values[1:])]
    gain = sum(max(0, x) for x in changes[:n]) / n
    loss = sum(max(0, -x) for x in changes[:n]) / n
    for x in changes[n:]:
        gain = (gain * (n - 1) + max(0, x)) / n
        loss = (loss * (n - 1) + max(0, -x)) / n
    if gain == loss == 0: return 50.0
    if loss == 0: return 100.0
    return 100 - 100 / (1 + gain / loss)


def efficiency(values, n=16):
    segment = values[-n-1:]
    path = sum(abs(b - a) for a, b in zip(segment, segment[1:]))
    return abs(segment[-1] - segment[0]) / path if path else 0.0


def trend(rows):
    closes = [r['c'] for r in rows]
    fast, slow = ema(closes, 12), ema(closes, 26)
    band = max(0.15 * atr(rows), 0.00025 * closes[-1])
    if fast - slow > band and closes[-1] > slow and closes[-1] > closes[-5]: return 1
    if slow - fast > band and closes[-1] < slow and closes[-1] < closes[-5]: return -1
    return 0


def higher_trends():
    result = {}
    for label, tf in [('D1', '1d'), ('H4', '4h'), ('H1', '1h')]:
        try:
            result[label] = trend(candles(tf, 40))
        except Exception as exc:
            print(f'{label} unavailable: {exc}')
            result[label] = None
    return result


def name(value):
    return {1: 'ВВЕРХ', -1: 'ВНИЗ', 0: 'НЕЙТРАЛЬНО', None: 'НЕТ ДАННЫХ'}[value]


def fmt(value):
    return f'{value:,.0f}'.replace(',', ' ')


def patterns(rows, volatility):
    a, b, c = rows[-3:]
    body = abs(c['c'] - c['o'])
    span = c['h'] - c['l']
    upper = c['h'] - max(c['o'], c['c'])
    lower = min(c['o'], c['c']) - c['l']
    prior = abs(b['c'] - b['o'])
    # Context excludes the signal candle itself.
    context = b['c'] - rows[-7]['c']
    result = []
    if span >= 0.5 * volatility and body <= 0.1 * span:
        result.append(('доджи', 0))
    if body > 0 and span >= 0.5 * volatility:
        if lower >= 2.2 * body and upper <= 0.5 * body and context < -volatility:
            result.append(('молот', 1))
        if upper >= 2.2 * body and lower <= 0.5 * body and context > volatility:
            result.append(('падающая звезда', -1))
    if prior > 0 and body > 1.1 * prior:
        if b['c'] < b['o'] and c['c'] > c['o'] and c['o'] <= b['c'] and c['c'] >= b['o']:
            result.append(('бычье поглощение', 1))
        if b['c'] > b['o'] and c['c'] < c['o'] and c['o'] >= b['c'] and c['c'] <= b['o']:
            result.append(('медвежье поглощение', -1))
    if c['h'] < b['h'] and c['l'] > b['l']:
        result.append(('внутренний бар', 0))
    if (all(x['c'] > x['o'] for x in (a, b, c)) and
            a['c'] < b['c'] < c['c']):
        result.append(('три растущие свечи', 1))
    if (all(x['c'] < x['o'] for x in (a, b, c)) and
            a['c'] > b['c'] > c['c']):
        result.append(('три падающие свечи', -1))
    return result


def analyze(rows, higher):
    closes = [x['c'] for x in rows]
    price = closes[-1]
    volatility = atr(rows)
    if volatility <= 0:
        raise RuntimeError('ATR=0')
    fast, slow = ema(closes, 12), ema(closes, 26)
    r = rsi(closes)
    er = efficiency(closes)
    delta1 = (price / closes[-5] - 1) * 100
    delta4 = (price / closes[-17] - 1) * 100
    support = min(x['l'] for x in rows[-9:-1])
    resistance = max(x['h'] for x in rows[-9:-1])
    vol1 = sum(x['v'] for x in rows[-4:])
    vol0 = sum(x['v'] for x in rows[-8:-4])
    ratio = vol1 / vol0 if vol0 > 0 else None
    direction = 0
    if fast - slow > 0.25 * volatility and price > slow and delta1 > 0.1 and delta4 > 0:
        direction = 1
    elif slow - fast > 0.25 * volatility and price < slow and delta1 < -0.1 and delta4 < 0:
        direction = -1
    if er < 0.25:
        direction = 0
    dominant = 0
    if higher['H1'] == higher['H4'] and higher['H1'] in (-1, 1):
        dominant = higher['H1']
    if direction and (higher['H1'] is None or higher['H4'] is None or
                      higher['H1'] == -direction or higher['H4'] == -direction):
        direction = 0
    pats = patterns(rows, volatility)
    bull = any(side == 1 for _, side in pats)
    bear = any(side == -1 for _, side in pats)
    # Doji/inside bar never independently validate a direction.
    prev_close = rows[-2]['c']
    breakout_up = price > resistance and prev_close <= resistance
    breakout_down = price < support and prev_close >= support
    avg_vol = sum(x['v'] for x in rows[-21:-1]) / 20
    vol_confirm = avg_vol > 0 and rows[-1]['v'] >= 1.5 * avg_vol
    event = ('ПРОБОЙ ВВЕРХ' if breakout_up and bull and vol_confirm and dominant != -1
             else 'ПРОБОЙ ВНИЗ' if breakout_down and bear and vol_confirm and dominant != 1
             else None)
    shock = abs(delta1) >= 1.2 or (ratio is not None and ratio >= 3)
    # Explicitly avoid presenting the trend as a fresh entry after an extended move.
    stretched = abs(price - slow) > 2.0 * volatility or (direction == 1 and r >= 75) or (direction == -1 and r <= 25)
    if stretched:
        direction = 0
    # A shock is not a sideways regime.
    regime = ('низкая направленность / возможный боковик' if er < 0.25
              else 'направленное движение или переход')
    move = volatility * math.sqrt(2)
    target = price + direction * move if direction else None
    cancel = price - direction * move if direction else None
    bar_end = rows[-1]['t'] + 900
    now = datetime.now(MSK)
    lines = [f'АРИИНА BTC | {SYMBOL} | v7.2',
             f'{now:%d.%m.%Y %H:%M} МСК | свеча закрыта {datetime.fromtimestamp(bar_end, MSK):%H:%M}',
             f'Цена: {price:,.2f} USDT',
             f'D1 {name(higher["D1"])} | H4 {name(higher["H4"])} | H1 {name(higher["H1"])}',
             f'ОСНОВНОЙ ТРЕНД: {name(dominant)} | УКЛОН 30–60м: {name(direction)}',
             f'Режим: {regime}',
             f'Поддержка: {fmt(support)} | сопротивление: {fmt(resistance)}',
             f'Изменение 1ч {delta1:+.2f}% | 4ч {delta4:+.2f}%',
             f'EMA12 {fmt(fast)} | EMA26 {fmt(slow)} | RSI14 {r:.1f}',
             f'ATR15м {volatility:.1f} | ER {er:.2f}',
             f'Объём 1ч {vol1:.2f} BTC' + (f' ({ratio:.2f}x предыдущего)' if ratio is not None else ''),
             'Паттерны: ' + (', '.join(p for p, _ in pats) if pats else 'нет')]
    if direction:
        lines.append(f'Условная цель: {fmt(target)} | отмена: {fmt(cancel)}')
    else:
        lines.append('Нет подтверждённого направления. Следить за пробоем диапазона.')
    if stretched:
        lines.append('⚠ Движение растянуто относительно EMA/ATR или RSI в крайней зоне: риск запоздалого сигнала.')
    if dominant and (higher['D1'] == -dominant):
        lines.append('⚠ Дневной тренд против H1/H4: конфликт старших масштабов.')
    if event:
        lines.append(f'⚠ СОБЫТИЕ: {event}, объём и свечной паттерн подтвердили пробой; продолжение не гарантировано.')
    if shock:
        lines.append('⚠ АНОМАЛИЯ: сильное движение/объём, направление следующей свечи неизвестно.')
    lines.append('Карта реальных стопов и ликвидаций НЕ подключена. Уровни основаны на свечах.')
    lines.append('Статистический сценарий, не гарантия и не торговая команда.')
    return '\n'.join(lines), {'bar_end': bar_end, 'price': price, 'direction': direction,
                                'target': target, 'cancel': cancel, 'regime': regime,
                                'event': event, 'shock': shock}


def read_json(path):
    try:
        with path.open(encoding='utf-8') as file:
            data = json.load(file)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.ariina_', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_history():
    if not HISTORY_PATH.exists():
        return []
    with HISTORY_PATH.open(encoding='utf-8', newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise RuntimeError('Forecast history format differs; preserve old file and migrate')
        return list(reader)


def save_history(rows):
    import io
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(rows[-1000:])
    atomic_write(HISTORY_PATH, out.getvalue())


def evaluate(history, rows):
    by_end = {r['t'] + 900: r['c'] for r in rows}
    for record in history:
        t = int(record['bar_end'])
        p = float(record['price'])
        d = int(record['direction'])
        for minutes in (30, 60):
            field = f'price_{minutes}'
            if record[field]:
                continue
            actual = by_end.get(t + minutes * 60)
            if actual is None:
                continue
            record[field] = f'{actual:.2f}'
            # Neutral means no meaningful move beyond 0.08%; threshold is provisional.
            actual_direction = 1 if actual > p * 1.0008 else (-1 if actual < p * 0.9992 else 0)
            record[f'correct_{minutes}'] = '1' if actual_direction == d else '0'


def stats(history):
    lines = []
    for minutes in (30, 60):
        valid = [r for r in history if r[f'correct_{minutes}'] in ('0', '1')]
        if len(valid) < 30:
            lines.append(f'История {minutes}м: {len(valid)} оценок, пока мало данных.')
        else:
            wins = sum(r[f'correct_{minutes}'] == '1' for r in valid)
            lines.append(f'История {minutes}м: {wins}/{len(valid)} ({wins/len(valid):.0%}) совпадений; '
                         'сигналы могут пересекаться по времени.')
    return '\n'.join(lines)


def send(message):
    if DRY_RUN:
        print(message)
        return
    if not TOKEN or not CHAT_ID:
        raise RuntimeError('Telegram secrets missing')
    url = f'https://api.telegram.org/bot{TOKEN}/sendMessage'
    result = fetch_json(url, {'chat_id': CHAT_ID, 'text': message})
    if not result.get('ok'):
        raise RuntimeError('Telegram rejected message')


def main():
    rows = candles()
    higher = higher_trends()
    report, forecast = analyze(rows, higher)
    bar_end = forecast['bar_end']
    state = read_json(STATE_PATH)
    history = read_history()
    evaluate(history, rows)
    if not any(r['bar_end'] == str(bar_end) for r in history):
        history.append({
            'bar_end': str(bar_end), 'price': f'{forecast["price"]:.2f}',
            'direction': str(forecast['direction']),
            'target': '' if forecast['target'] is None else f'{forecast["target"]:.2f}',
            'cancel': '' if forecast['cancel'] is None else f'{forecast["cancel"]:.2f}',
            'regime': forecast['regime'], 'price_30': '', 'price_60': '',
            'correct_30': '', 'correct_60': ''})
    slot = bar_end // 1800
    regular = bar_end % 1800 == 0 and state.get('regular_slot') != slot
    # Alert only on a NEW confirmed breakout; shock by itself is not a new pattern.
    event_key = f'{bar_end}:{forecast["event"]}' if forecast['event'] else None
    alert = bool(event_key and state.get('last_event') != event_key and
                 bar_end - int(state.get('last_alert_bar', 0)) >= 7200)
    if regular or alert:
        message = report + '\n' + stats(history)
        if alert and not regular:
            message = '⚠ ВНЕОЧЕРЕДНОЕ СОБЫТИЕ\n' + message
        send(message)
        if regular:
            state['regular_slot'] = slot
        if alert:
            state['last_alert_bar'] = bar_end
            state['last_event'] = event_key
    else:
        print('15m analysis done, no scheduled report/alert.')
    if not DRY_RUN:
        # NOTE: Persistence must be configured by the workflow/host.
        save_history(history)
        atomic_write(STATE_PATH, json.dumps(state, ensure_ascii=False))
    else:
        print('DRY_RUN: no files modified, no Telegram message sent.')


if __name__ == '__main__':
    main()
