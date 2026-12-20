
"""Ariina BTC analyst, standard library only.
Required env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (unless BOT_DRY_RUN=1).
Optional: BOT_DATA_DIR (persistent directory), BOT_DRY_RUN=1, BOT_PAIR=XBTUSDT.
GitHub Actions runners are ephemeral: persist BOT_DATA_DIR between runs to retain history.
This is research, not an automated trading system.
"""
import csv
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

MSK = timezone(timedelta(hours=3))
PAIR = os.getenv('BOT_PAIR', 'XBTUSDT')
TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '')
DRY_RUN = os.getenv('BOT_DRY_RUN', '0') == '1'
DATA_DIR = Path(os.getenv('BOT_DATA_DIR', '.'))
STATE_PATH = DATA_DIR / 'btc_state.json'
LOG_PATH = DATA_DIR / 'btc_predictions.csv'
FIELDS = ['bar_ts', 'price', 'direction', 'target', 'cancel', 'status', 'future_price', 'return_pct']


def http_json(url, payload=None):
    data = urllib.parse.urlencode(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={'User-Agent': 'AriinaBTCBot/2.0'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def send(message):
    if DRY_RUN:
        print(message)
        return
    if not TOKEN or not CHAT_ID:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID')
    result = http_json(f'https://api.telegram.org/bot{TOKEN}/sendMessage',
                       {'chat_id': CHAT_ID, 'text': message})
    if not result.get('ok'):
        raise RuntimeError('Telegram rejected the message')


def candles(interval, minimum):
    url = ('https://api.kraken.com/0/public/OHLC?' +
           urllib.parse.urlencode({'pair': PAIR, 'interval': interval}))
    data = http_json(url)
    if data.get('error'):
        raise RuntimeError(f'Kraken {interval}m: {data["error"]}')
    result = data['result']
    key = next(k for k in result if k != 'last')
    now = time.time()
    items = {}
    for raw in result[key]:
        t = int(raw[0])
        if t + interval * 60 > now:
            continue
        row = {'t': t, 'o': float(raw[1]), 'h': float(raw[2]),
               'l': float(raw[3]), 'c': float(raw[4]), 'v': float(raw[6])}
        if not all(math.isfinite(row[k]) for k in ('o', 'h', 'l', 'c', 'v')):
            continue
        if row['l'] <= 0 or row['h'] < row['l'] or not row['l'] <= row['o'] <= row['h'] or not row['l'] <= row['c'] <= row['h'] or row['v'] < 0:
            continue
        items[t] = row
    series = [items[t] for t in sorted(items)]
    if len(series) < minimum:
        raise RuntimeError(f'Only {len(series)} of {minimum} required {interval}m candles')
    if now - (series[-1]['t'] + interval * 60) > interval * 60 * 2 + 60:
        raise RuntimeError(f'Stale {interval}m candles')
    if any(b['t'] - a['t'] != interval * 60 for a, b in zip(series[-minimum:], series[-minimum+1:])):
        raise RuntimeError(f'Gaps in recent {interval}m candles')
    return series


def ema(values, n):
    if len(values) < n:
        raise ValueError('EMA: insufficient history')
    out = sum(values[:n]) / n
    a = 2 / (n + 1)
    for x in values[n:]:
        out += a * (x - out)
    return out


def rsi(rows, n=14):
    c = [x['c'] for x in rows]
    changes = [b-a for a, b in zip(c, c[1:])]
    if len(changes) < n:
        raise ValueError('RSI: insufficient history')
    gain = sum(max(x, 0) for x in changes[:n]) / n
    loss = sum(max(-x, 0) for x in changes[:n]) / n
    for x in changes[n:]:
        gain = (gain * (n-1) + max(x, 0)) / n
        loss = (loss * (n-1) + max(-x, 0)) / n
    if gain == loss == 0:
        return 50.0
    return 100.0 if loss == 0 else 100 - 100/(1 + gain/loss)


def atr(rows, n=14):
    tr = [max(b['h']-b['l'], abs(b['h']-a['c']), abs(b['l']-a['c']))
          for a, b in zip(rows, rows[1:])]
    if len(tr) < n:
        raise ValueError('ATR: insufficient history')
    value = sum(tr[:n]) / n
    for x in tr[n:]:
        value = (value * (n-1) + x) / n
    return value


def trend(rows):
    closes = [x['c'] for x in rows]
    e12, e26 = ema(closes, 12), ema(closes, 26)
    price = closes[-1]
    threshold = max(atr(rows) * 0.10, price * 0.0002)
    if e12 > e26 + threshold and price > e26:
        return 'ВВЕРХ'
    if e12 < e26 - threshold and price < e26:
        return 'ВНИЗ'
    return 'НЕЙТРАЛЬНО'


def patterns(rows):
    a, b = rows[-2:]
    body = abs(b['c']-b['o'])
    spread = b['h']-b['l']
    names = []
    if spread > 0 and body/spread < 0.1:
        names.append('доджи')
    if a['c'] < a['o'] and b['c'] > b['o'] and b['o'] <= a['c'] and b['c'] >= a['o']:
        names.append('бычье поглощение')
    if a['c'] > a['o'] and b['c'] < b['o'] and b['o'] >= a['c'] and b['c'] <= a['o']:
        names.append('медвежье поглощение')
    if spread > 0 and body > 0 and min(b['o'], b['c'])-b['l'] > 2*body and b['h']-max(b['o'], b['c']) < body:
        names.append('свеча с длинной нижней тенью')
    if spread > 0 and body > 0 and b['h']-max(b['o'], b['c']) > 2*body and min(b['o'], b['c'])-b['l'] < body:
        names.append('свеча с длинной верхней тенью')
    return ', '.join(names) if names else 'выраженных моделей нет'


def read_state():
    if not STATE_PATH.exists():
        return {}
    try:
        state = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        raise RuntimeError('State file damaged; refusing to overwrite')


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.btc_', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(value, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_log():
    if not LOG_PATH.exists():
        return []
    try:
        with LOG_PATH.open('r', newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != FIELDS:
                raise RuntimeError('Prediction CSV schema mismatch; refusing overwrite')
            rows = list(reader)
        for row in rows:
            int(row['bar_ts'])
            for key in ('price', 'target', 'cancel'):
                float(row[key])
            if row['status'] not in ('pending', 'up', 'down', 'flat', 'na'):
                raise ValueError('Invalid status')
        return rows
    except (OSError, ValueError, KeyError) as error:
        raise RuntimeError(f'Prediction CSV invalid: {error}') from error


def atomic_csv(rows):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.btc_', dir=str(LOG_PATH.parent))
    try:
        with os.fdopen(fd, 'w', newline='', encoding='utf-8') as out:
            writer = csv.DictWriter(out, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, LOG_PATH)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def evaluate(rows, cs):
    by_ts = {c['t']: c for c in cs}
    latest = cs[-1]['t'] + 300
    for row in rows:
        if row['status'] != 'pending':
            continue
        t0 = int(row['bar_ts'])
        if latest < t0 + 3600:
            continue
        # A complete 60m outcome needs 12 subsequent 5m closes.
        future = [by_ts.get(t0 + i*300) for i in range(12)]
        if any(x is None for x in future):
            row['status'] = 'na'
            continue
        old = float(row['price'])
        new = future[-1]['c']
        change = (new / old - 1) * 100
        row['future_price'] = f'{new:.2f}'
        row['return_pct'] = f'{change:.3f}'
        row['status'] = 'up' if change > 0.1 else 'down' if change < -0.1 else 'flat'


def history_stats(rows):
    valid = [x for x in rows if x['status'] in ('up', 'down', 'flat')]
    directed = [x for x in valid if x['direction'] in ('ВВЕРХ', 'ВНИЗ')]
    hits = sum((x['direction'] == 'ВВЕРХ' and x['status'] == 'up') or
               (x['direction'] == 'ВНИЗ' and x['status'] == 'down') for x in directed)
    if not directed:
        return f'Проверка 1ч: {len(valid)} оценённых; направленных прогнозов пока нет.'
    return (f'Проверка 1ч: {hits}/{len(directed)} направленных прогнозов совпали '
            f'({hits/len(directed)*100:.0f}%); всего оценено {len(valid)}.')


def build(cs5, cs60, cs240, cs1440, previous):
    last = cs5[-1]
    price = last['c']
    a = atr(cs5)
    if a <= 0 or price <= 0:
        raise RuntimeError('Invalid ATR or price')
    t5, t1, t4, td = [trend(x) for x in (cs5, cs60, cs240, cs1440)]
    closes = [x['c'] for x in cs5]
    change15 = (price / closes[-4] - 1)*100
    change60 = (price / closes[-13] - 1)*100
    r = rsi(cs5)
    recent = cs5[-12:]
    earlier = cs5[-24:-12]
    volume = sum(x['v'] for x in recent)
    old_volume = sum(x['v'] for x in earlier)
    ratio = volume / old_volume if old_volume > 0 else None
    resistance = max(x['h'] for x in cs5[-14:-2])
    support = min(x['l'] for x in cs5[-14:-2])
    votes = [t1, t4, td]
    up = votes.count('ВВЕРХ')
    down = votes.count('ВНИЗ')
    if up >= 2 and down == 0 and t5 == 'ВВЕРХ' and r < 75:
        raw = 'ВВЕРХ'
    elif down >= 2 and up == 0 and t5 == 'ВНИЗ' and r > 25:
        raw = 'ВНИЗ'
    elif up == 0 and down == 0:
        raw = 'БОКОВИК'
    else:
        raw = 'НЕОПРЕДЕЛЁННО'
    # Do not treat a new bar's bias as an already-confirmed breakout.
    if raw == 'ВВЕРХ':
        confirmed = price > resistance and cs5[-2]['c'] > resistance
    elif raw == 'ВНИЗ':
        confirmed = price < support and cs5[-2]['c'] < support
    else:
        confirmed = False
    # Hysteresis: require two distinct 5m bar observations before changing the shown bias.
    bar_end = last['t'] + 300
    shown = previous.get('shown', 'НЕОПРЕДЕЛЁННО')
    pending = previous.get('pending')
    count = int(previous.get('count', 0))
    if previous.get('last_bar') != bar_end:
        if raw == shown:
            pending, count = None, 0
        elif raw == pending:
            count += 1
        else:
            pending, count = raw, 1
        if count >= 2:
            shown, pending, count = raw, None, 0
    state = {'shown': shown, 'pending': pending, 'count': count,
             'last_bar': bar_end}
    shock = ((abs(change60) >= 1.5) or (ratio is not None and ratio >= 5))
    step = max(a*math.sqrt(12), price*0.002)
    up_target = max(price, resistance) + step
    down_target = min(price, support) - step
    lines = [
        f'BTC/USDT | {datetime.now(MSK):%d.%m.%Y %H:%M} МСК',
        f'Kraken | закрытая 5м свеча {datetime.fromtimestamp(bar_end, MSK):%d.%m %H:%M} МСК',
        f'Цена: {price:,.2f} USDT | 15м {change15:+.2f}% | 1ч {change60:+.2f}%',
        f'ТАЙМФРЕЙМЫ: 1д {td} | 4ч {t4} | 1ч {t1} | 5м {t5}',
        f'ОСНОВНОЙ УКЛОН: {shown} (текущая оценка: {raw})',
        f'Пробой: {"подтверждён" if confirmed else "НЕ подтверждён"}; уровни на момент отчёта.',
        f'РОСТ: при закреплении выше {resistance:,.0f} → ориентир {up_target:,.0f} USDT.',
        f'ПАДЕНИЕ: при закреплении ниже {support:,.0f} → ориентир {down_target:,.0f} USDT.',
        f'БОКОВИК: пока цена между {support:,.0f} и {resistance:,.0f} USDT.',
        f'RSI14 {r:.1f} | ATR14(5м) {a:.1f} | объём 1ч {volume:.3f} BTC' +
        (f' ({ratio:.2f}× прошлого часа)' if ratio is not None else ''),
        f'Свечные модели 5м: {patterns(cs5)} (контекст, не отдельный сигнал).',
    ]
    if shock:
        lines.append('⚠️ Резкая волатильность/объём: повышен риск ложных пробоев и разворотов.')
    lines.append('Новости и геополитика: не проверены, в оценку не включены.')
    lines.append('Сценарии условные; уровни не гарантируют движение цены.')
    record = {'bar_ts': str(bar_end), 'price': f'{price:.2f}',
              'direction': shown, 'target': f'{up_target if shown == "ВВЕРХ" else down_target if shown == "ВНИЗ" else price:.2f}',
              'cancel': f'{support if shown == "ВВЕРХ" else resistance if shown == "ВНИЗ" else price:.2f}',
              'status': 'pending', 'future_price': '', 'return_pct': ''}
    return '\n'.join(lines), state, record


def main():
    cs5 = candles(5, 60)
    cs60 = candles(60, 40)
    cs240 = candles(240, 40)
    cs1440 = candles(1440, 40)
    previous = read_state()
    rows = read_log()
    evaluate(rows, cs5)
    message, state, record = build(cs5, cs60, cs240, cs1440, previous)
    bar = record['bar_ts']
    if any(x['bar_ts'] == bar for x in rows):
        print('This 5m candle has already been processed; no duplicate report')
        return
    rows.append(record)
    message += '\n' + history_stats(rows)
    if DRY_RUN:
        print(message)
        print('\nDRY RUN: no Telegram message or state/log files written')
        return
    # Persist state and prediction before sending; Telegram cannot guarantee exactly-once
    # delivery if a network failure occurs after acceptance. Do not automatically resend.
    atomic_csv(rows)
    atomic_json(STATE_PATH, state)
    send(message)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'BTC bot error: {type(exc).__name__}: {exc}')
        raise

