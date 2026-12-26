"""Ariina BTC v8.3.1, experimental bot. Python 3.11+, stdlib only.
Uses Toobit public candles; GitHub Contents API state; Telegram Bot API.
Set BOT_DRY_RUN=1 to print report without network writes or Telegram sends.
"""
import base64
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
CHAT = os.getenv('TELEGRAM_CHAT_ID', '')
GH_TOKEN = os.getenv('GITHUB_TOKEN', '')
REPO = os.getenv('GITHUB_REPOSITORY', '')
BRANCH = os.getenv('GITHUB_REF_NAME', 'main')
MANUAL = os.getenv('GITHUB_EVENT_NAME') == 'workflow_dispatch' or os.getenv('BOT_MANUAL') == '1'
DRY = os.getenv('BOT_DRY_RUN') == '1'
MSK = timezone(timedelta(hours=3))
SYMBOL = 'BTCUSDT'
STATE_PATH = 'ariina_v83_state.json'
MAX_AGE = 1800
MAX_PREDICTIONS = 1000


def http_json(url, payload=None, headers=None, form=False, method=None):
    body = None if payload is None else (urllib.parse.urlencode(payload) if form else json.dumps(payload)).encode()
    h = {'User-Agent': 'AriinaBTC/8.3.1', 'Accept': 'application/json'}
    if body is not None:
        h['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)


def fetch_candles(interval, seconds, minimum=60):
    url = 'https://api.toobit.com/quote/v1/klines?' + urllib.parse.urlencode(
        {'symbol': SYMBOL, 'interval': interval, 'limit': 500})
    data = http_json(url)
    if isinstance(data, dict):
        if data.get('code') not in (None, 0, '0', 200, '200'):
            raise RuntimeError('Toobit API error: ' + interval)
        data = data.get('data') or data.get('result') or []
    if not isinstance(data, list):
        raise RuntimeError('Invalid Toobit response')
    now = time.time()
    unique = {}
    for item in data:
        try:
            t = int(float(item[0]))
            t = t // 1000 if t > 10**12 else t
            o, h, l, c, v = map(float, item[1:6])
            if (t % seconds or t + seconds > now or
                not all(map(math.isfinite, (o, h, l, c, v))) or
                l <= 0 or h < l or not l <= o <= h or not l <= c <= h or v < 0):
                continue
            unique[t] = {'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    rows = [unique[k] for k in sorted(unique)]
    if len(rows) < minimum or any(b['t'] - a['t'] != seconds for a, b in zip(rows[-40:-1], rows[-39:])):
        raise RuntimeError('Missing or discontinuous closed candles: ' + interval)
    if now - (rows[-1]['t'] + seconds) > seconds + 240:
        raise RuntimeError('Stale candles: ' + interval)
    return rows


def ema(xs, n):
    if len(xs) < n:
        raise ValueError('EMA insufficient data')
    e = sum(xs[:n]) / n
    for x in xs[n:]:
        e += (x - e) * 2 / (n + 1)
    return e


def atr(rows, n=14):
    if len(rows) < n + 1:
        raise ValueError('ATR insufficient data')
    tr = [max(b['h'] - b['l'], abs(b['h'] - a['c']), abs(b['l'] - a['c']))
          for a, b in zip(rows, rows[1:])]
    result = sum(tr[:n]) / n
    for x in tr[n:]:
        result = (result * (n - 1) + x) / n
    return result


def rsi(xs, n=14):
    if len(xs) < n + 1:
        raise ValueError('RSI insufficient data')
    changes = [b - a for a, b in zip(xs, xs[1:])]
    gain = sum(max(x, 0) for x in changes[:n]) / n
    loss = sum(max(-x, 0) for x in changes[:n]) / n
    for x in changes[n:]:
        gain = (gain * (n - 1) + max(x, 0)) / n
        loss = (loss * (n - 1) + max(-x, 0)) / n
    return 50.0 if gain == loss == 0 else 100.0 if loss == 0 else 0.0 if gain == 0 else 100 - 100 / (1 + gain / loss)


def zscore(xs, n=20):
    if len(xs) < n:
        raise ValueError('Z insufficient data')
    tail = xs[-n:]
    avg = sum(tail) / n
    sd = math.sqrt(sum((x - avg) ** 2 for x in tail) / n)
    return (xs[-1] - avg) / sd if sd else 0.0


def trend(rows):
    xs = [r['c'] for r in rows]
    e12, e26 = ema(xs, 12), ema(xs, 26)
    band = max(atr(rows) * 0.12, xs[-1] * 0.00025)
    if e12 > e26 + band and xs[-1] > e26:
        return 1
    if e26 > e12 + band and xs[-1] < e26:
        return -1
    return 0


def label(d):
    return 'ВВЕРХ' if d > 0 else 'ВНИЗ' if d < 0 else 'БОКОВИК'


def fmt(x):
    return f'{x:,.0f}'.replace(',', ' ')


def patterns(rows):
    if len(rows) < 22:
        return []
    a, b, c = rows[-3:]
    body = lambda x: abs(x['c'] - x['o'])
    avg = sum(body(x) for x in rows[-21:-1]) / 20
    av = sum(x['v'] for x in rows[-21:-1]) / 20
    if not av or c['v'] < av * 1.15:
        return []
    found = []
    if body(b) >= avg * .4 and body(c) >= body(b) * 1.05:
        if b['c'] < b['o'] and c['c'] > c['o'] and c['o'] <= b['c'] and c['c'] >= b['o']:
            found.append(('Бычье поглощение', 1, 2))
        if b['c'] > b['o'] and c['c'] < c['o'] and c['o'] >= b['c'] and c['c'] <= b['o']:
            found.append(('Медвежье поглощение', -1, 2))
    if body(c) >= max(avg * .15, c['c'] * .00001):
        upper = c['h'] - max(c['o'], c['c'])
        lower = min(c['o'], c['c']) - c['l']
        if lower >= 2 * body(c) and upper <= .4 * body(c):
            found.append(('Бычий пинбар', 1, 2))
        if upper >= 2 * body(c) and lower <= .4 * body(c):
            found.append(('Медвежий пинбар', -1, 2))
    return found


def report(r15, r1, r4, rd):
    price = r15[-1]['c']
    bar_end = r15[-1]['t'] + 900
    a = atr(r15)
    t15, t1, t4, td = [trend(x) for x in (r15, r1, r4, rd)]
    xs = [r['c'] for r in r15]
    rs = rsi(xs)
    rs2 = rsi(xs, 2)
    z = zscore(xs)
    momentum = (price / xs[-5] - 1) * 100
    vol = sum(x['v'] for x in r15[-4:])
    prev = sum(x['v'] for x in r15[-8:-4])
    ratio = vol / prev if prev else 1
    pats = patterns(r15)
    score = 2 * t15 + 3 * t1 + 3 * t4 + td + sum(d * s for _, d, s in pats)
    score += 1 if momentum >= .25 else -1 if momentum <= -.25 else 0
    direction = 1 if score >= 5 and t1 == 1 and t4 >= 0 and ratio >= .3 else \
                -1 if score <= -5 and t1 == -1 and t4 <= 0 and ratio >= .3 else 0
    stretched = rs >= 70 or rs <= 30 or abs(price - ema(xs, 26)) >= a * 2.2 or abs(z) >= 2.8
    if stretched:
        direction = 0
    support = min(x['l'] for x in r15[-9:-1])
    resistance = max(x['h'] for x in r15[-9:-1])
    up = max(price + a * math.sqrt(3), resistance + a * .2)
    down = min(price - a * math.sqrt(3), support - a * .2)
    target = up if direction > 0 else down if direction < 0 else price
    countertrend = (td == -1 or t4 == -1) and t15 == 1
    risks = []
    if stretched:
        risks.append('перегрев / растяжение')
    if ratio < .3:
        risks.append('очень низкий объём')
    if td * t4 == -1:
        risks.append('конфликт D1/H4')
    if t1 * t4 == -1:
        risks.append('конфликт H1/H4')
    if rs2 >= 90 or rs2 <= 10:
        risks.append('крайний RSI(2)')
    now = datetime.now(MSK)
    lines = [
        'АРИИНА BTC | Toobit | v8.3.1',
        f'{now:%d.%m %H:%M} МСК | свеча {datetime.fromtimestamp(bar_end, MSK):%d.%m %H:%M}',
        f'Цена: {price:,.2f} USDT',
        f'D1 {label(td)} | H4 {label(t4)} | H1 {label(t1)} | 15м {label(t15)}',
        f'ОСНОВНОЙ УКЛОН 30–60м: {label(direction)}',
        'Риск: ' + ('; '.join(risks) if risks else 'обычный'),
        f'Поддержка: {fmt(support)} | сопротивление: {fmt(resistance)}',
        f'RSI14 {rs:.1f} | RSI2 {rs2:.1f} | Z20 {z:+.2f} | ATR15м {a:.1f}',
        f'EMA12 {fmt(ema(xs, 12))} | EMA26 {fmt(ema(xs, 26))}',
        f'Изменение 1ч: {momentum:+.2f}% | объём 1ч: {vol:.1f} ({ratio:.2f}x)',
        'Паттерны: ' + ('; '.join(p[0] for p in pats) if pats else 'нет'),
    ]
    if countertrend:
        lines.append('Рост на 15м против старшего снижения: ОТСКОК ПРОТИВ ТРЕНДА, не подтверждённый разворот.')
    lines += [
        f'СЦЕНАРИЙ ВВЕРХ: закрепление выше {fmt(resistance)} → цель ≈ {fmt(up)}; отмена ниже {fmt(support)}.',
        f'СЦЕНАРИЙ ВНИЗ: закрепление ниже {fmt(support)} → цель ≈ {fmt(down)}; отмена выше {fmt(resistance)}.',
        f'СЦЕНАРИЙ БОКОВИК: {fmt(support)}–{fmt(resistance)} до подтверждённого пробоя.',
        'Реальные заявки и ликвидации не подключены. Не торговая команда.'
    ]
    strong = (direction != 0 and not stretched and ratio >= 1.2 and
              t1 == direction and t4 in (0, direction) and td in (0, direction) and
              any(d == direction and s >= 2 for _, d, s in pats))
    return '\n'.join(lines), direction, strong, bar_end, price, target


def default_state():
    return {'predictions': [], 'sent': {}, 'last_regular_slot': None,
            'stats': {}, 'last_prediction': None}


def normalize_state(s):
    if not isinstance(s, dict):
        s = {}
    if not isinstance(s.get('predictions'), list):
        s['predictions'] = []
    if not isinstance(s.get('sent'), dict):
        s['sent'] = {}
    if not isinstance(s.get('stats'), dict):
        s['stats'] = {}
    s.setdefault('last_regular_slot', None)
    s.setdefault('last_prediction', None)
    return s


def state_url():
    return 'https://api.github.com/repos/' + REPO + '/contents/' + STATE_PATH


def gh_headers():
    return {'Authorization': 'Bearer ' + GH_TOKEN,
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28'}


def load_state():
    if DRY:
        return default_state(), None
    if not GH_TOKEN or not REPO:
        if os.getenv('GITHUB_ACTIONS') == 'true':
            raise RuntimeError('Missing GITHUB_TOKEN or GITHUB_REPOSITORY')
        try:
            with open(STATE_PATH, encoding='utf-8') as f:
                return normalize_state(json.load(f)), None
        except FileNotFoundError:
            return default_state(), None
    try:
        o = http_json(state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                      headers=gh_headers())
        return normalize_state(json.loads(base64.b64decode(o['content']).decode())), o['sha']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return default_state(), None
        raise


def merge_states(remote, local):
    merged = normalize_state(dict(remote))
    by_t = {p['t']: dict(p) for p in merged['predictions']
            if isinstance(p, dict) and 't' in p}
    for p in local['predictions']:
        if not isinstance(p, dict) or 't' not in p:
            continue
        old = by_t.setdefault(p['t'], {})
        for k, v in p.items():
            if k not in old or k.startswith(('correct_at_', 'target_hit_at_')):
                old[k] = v
    merged['predictions'] = sorted(by_t.values(), key=lambda p: p['t'])[-MAX_PREDICTIONS:]
    for k, v in local['sent'].items():
        merged['sent'][k] = max(merged['sent'].get(k, 0), v)
    a, b = merged.get('last_regular_slot'), local.get('last_regular_slot')
    if b is not None and (a is None or int(b) > int(a)):
        merged['last_regular_slot'] = b
    lp = [x for x in (merged.get('last_prediction'), local.get('last_prediction'))
          if x is not None]
    merged['last_prediction'] = max(lp, key=int) if lp else None
    recompute_stats(merged)
    return merged


def save_state(state, sha):
    if DRY:
        return
    current = state
    recompute_stats(current)
    current['predictions'] = sorted(current['predictions'],
                                    key=lambda p: p['t'])[-MAX_PREDICTIONS:]
    for attempt in range(3):
        payload = {
            'message': 'Update Ariina 8.3.1 state [skip ci]',
            'content': base64.b64encode(
                json.dumps(current, ensure_ascii=False, separators=(',', ':')).encode()
            ).decode(),
            'branch': BRANCH
        }
        if sha:
            payload['sha'] = sha
        try:
            http_json(state_url(), payload, gh_headers(), method='PUT')
            return
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or attempt == 2:
                raise
            obj = http_json(state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                            headers=gh_headers())
            current = merge_states(
                json.loads(base64.b64decode(obj['content']).decode()), current)
            sha = obj['sha']


def recompute_stats(state):
    stats = {}
    for p in state['predictions']:
        for minutes in (30, 60):
            key = str(minutes)
            if 'correct_at_' + key not in p:
                continue
            s = stats.setdefault(key, {'total': 0, 'correct': 0,
                                        'target_total': 0, 'target_hit': 0})
            s['total'] += 1
            s['correct'] += int(bool(p['correct_at_' + key]))
            if p.get('direction') in (-1, 1):
                s['target_total'] += 1
                s['target_hit'] += int(bool(p.get('target_hit_at_' + key)))
    state['stats'] = stats


def evaluate(state, rows):
    by_start = {r['t']: r for r in rows}
    now = time.time()
    for p in state['predictions']:
        for minutes in (30, 60):
            k = str(minutes)
            if 'correct_at_' + k in p:
                continue
            start = p['t']
            end = start + minutes * 60
            needed = [by_start.get(t) for t in range(start, end, 900)]
            if any(x is None for x in needed):
                continue
            actual = needed[-1]['c']
            delta = actual / p['price'] - 1
            real = 1 if delta > .0008 else -1 if delta < -.0008 else 0
            d = p.get('direction', 0)
            p['correct_at_' + k] = (real == d)
            p['target_hit_at_' + k] = (
                any(r['h'] >= p['target'] for r in needed) if d > 0
                else any(r['l'] <= p['target'] for r in needed) if d < 0
                else False
            )
    state['predictions'] = state['predictions'][-MAX_PREDICTIONS:]
    recompute_stats(state)


def telegram(msg):
    if DRY:
        print(msg)
        return True
    if not TOKEN or not CHAT:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID')
    for i in range(0, len(msg), 3900):
        result = http_json('https://api.telegram.org/bot' + TOKEN + '/sendMessage',
                           {'chat_id': CHAT, 'text': msg[i:i + 3900]}, form=True)
        if not result.get('ok'):
            return False
    return True


def main():
    r15 = fetch_candles('15m', 900, 130)
    r1 = fetch_candles('1h', 3600)
    r4 = fetch_candles('4h', 14400)
    rd = fetch_candles('1d', 86400)
    state, sha = load_state()
    evaluate(state, r15)
    msg, direction, strong, bar_end, price, target = report(r15, r1, r4, rd)
    if time.time() - bar_end > MAX_AGE:
        print('Stale analysis; no Telegram message')
        save_state(state, sha)
        return
    for minutes in (30, 60):
        s = state['stats'].get(str(minutes), {})
        msg += (f"\nИстория {minutes}м: направления {s.get('correct', 0)}/{s.get('total', 0)}; "
                f"касания цели {s.get('target_hit', 0)}/{s.get('target_total', 0)}")
    slot = bar_end // 1800
    due = state['last_regular_slot'] != slot
    alert = strong and not due
    key = ('manual:' if MANUAL else 'regular:' if due else 'alert:') + str(bar_end)
    send_now = MANUAL or ((due or alert) and key not in state['sent'])
    if not any(p.get('t') == bar_end for p in state['predictions']):
        state['predictions'].append({'t': bar_end, 'price': price,
                                     'target': target, 'direction': direction})
        state['last_prediction'] = str(bar_end)
    cutoff = time.time() - 3 * 86400
    state['sent'] = {k: v for k, v in state['sent'].items()
                     if isinstance(v, (int, float)) and v >= cutoff}
    if send_now:
        prefix = ('РУЧНОЙ ЗАПУСК\n' if MANUAL
                  else '⚠ ВНЕОЧЕРЕДНОЙ ПАТТЕРН\n' if alert else '')
        try:
            ok = telegram(prefix + msg)
        except Exception as e:
            print('Telegram error:', e)
            ok = False
        if ok:
            state['sent'][key] = int(time.time())
            if due and not MANUAL:
                state['last_regular_slot'] = slot
    save_state(state, sha)
    if not send_now:
        print('Analysis complete; notification not due')


if __name__ == '__main__':
    main()
