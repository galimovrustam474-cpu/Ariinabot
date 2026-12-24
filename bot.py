"""Ariina BTC v8.2 fixed. Python 3.11+, standard library only."""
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
STATE_PATH = 'ariina_v82_state.json'
MAX_AGE = 1800


def http_json(url, payload=None, headers=None, form=False, method=None):
    body = None
    if payload is not None:
        body = (urllib.parse.urlencode(payload) if form else json.dumps(payload)).encode('utf-8')
    h = {'User-Agent': 'AriinaBTC/8.2-fixed', 'Accept': 'application/json'}
    if body is not None:
        h['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    if headers:
        h.update(headers)
    request = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response)


def telegram(message):
    if DRY:
        print(message)
        return True
    if not TOKEN or not CHAT:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID')
    for i in range(0, len(message), 3900):
        result = http_json('https://api.telegram.org/bot' + TOKEN + '/sendMessage',
                           {'chat_id': CHAT, 'text': message[i:i + 3900]}, form=True)
        if not result.get('ok'):
            return False
    return True


def fetch_candles(interval, seconds, minimum=60):
    url = 'https://api.toobit.com/quote/v1/klines?' + urllib.parse.urlencode(
        {'symbol': SYMBOL, 'interval': interval, 'limit': 200})
    data = http_json(url)
    if isinstance(data, dict):
        if data.get('code') not in (None, 0, '0', 200, '200'):
            raise RuntimeError('Toobit API error: ' + interval)
        data = data.get('data') or data.get('result') or []
    if not isinstance(data, list):
        raise RuntimeError('Invalid Toobit response: ' + interval)
    now = time.time()
    unique = {}
    for item in data:
        try:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            t = int(float(item[0]))
            if t > 10**12:
                t //= 1000
            o, h, l, c, v = map(float, item[1:6])
            if (t % seconds or t + seconds > now or
                not all(math.isfinite(x) for x in (o, h, l, c, v)) or
                l <= 0 or h < l or not l <= o <= h or not l <= c <= h or v < 0):
                continue
            unique[t] = {'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}
        except (ValueError, TypeError, OverflowError):
            continue
    rows = [unique[t] for t in sorted(unique)]
    if len(rows) < minimum:
        raise RuntimeError('Not enough closed candles: ' + interval)
    if any(b['t'] - a['t'] != seconds for a, b in zip(rows[-40:-1], rows[-39:])):
        raise RuntimeError('Candle gaps: ' + interval)
    if now - (rows[-1]['t'] + seconds) > seconds + 240:
        raise RuntimeError('Stale candles: ' + interval)
    return rows


def ema(values, n):
    if len(values) < n:
        raise ValueError('Not enough EMA data')
    result = sum(values[:n]) / n
    for x in values[n:]:
        result += (x - result) * 2 / (n + 1)
    return result


def atr(rows, n=14):
    if len(rows) < n + 1:
        raise ValueError('Not enough ATR data')
    tr = [max(b['h'] - b['l'], abs(b['h'] - a['c']), abs(b['l'] - a['c']))
          for a, b in zip(rows, rows[1:])]
    result = sum(tr[:n]) / n
    for x in tr[n:]:
        result = (result * (n - 1) + x) / n
    return result


def rsi(values, n=14):
    if len(values) < n + 1:
        raise ValueError('Not enough RSI data')
    changes = [b - a for a, b in zip(values, values[1:])]
    gain = sum(max(x, 0) for x in changes[:n]) / n
    loss = sum(max(-x, 0) for x in changes[:n]) / n
    for x in changes[n:]:
        gain = (gain * (n - 1) + max(x, 0)) / n
        loss = (loss * (n - 1) + max(-x, 0)) / n
    if gain == loss == 0:
        return 50.0
    if loss == 0:
        return 100.0
    if gain == 0:
        return 0.0
    return 100 - 100 / (1 + gain / loss)


def trend(rows):
    closes = [r['c'] for r in rows]
    e12, e26 = ema(closes, 12), ema(closes, 26)
    band = max(atr(rows) * 0.12, closes[-1] * 0.00025)
    if e12 > e26 + band and closes[-1] > e26:
        return 1
    if e26 > e12 + band and closes[-1] < e26:
        return -1
    return 0


def patterns(rows):
    if len(rows) < 22:
        return []
    a, b, c = rows[-3:]
    body = lambda x: abs(x['c'] - x['o'])
    upper = lambda x: x['h'] - max(x['o'], x['c'])
    lower = lambda x: min(x['o'], x['c']) - x['l']
    avg = sum(body(x) for x in rows[-21:-1]) / 20
    av = sum(x['v'] for x in rows[-21:-1]) / 20
    volume_ok = av > 0 and c['v'] >= av * 1.15
    found = []
    if volume_ok and body(b) >= avg * 0.4 and body(c) >= body(b) * 1.05:
        if b['c'] < b['o'] and c['c'] > c['o'] and c['o'] <= b['c'] and c['c'] >= b['o']:
            found.append(('Бычье поглощение', 1, 2))
        elif b['c'] > b['o'] and c['c'] < c['o'] and c['o'] >= b['c'] and c['c'] <= b['o']:
            found.append(('Медвежье поглощение', -1, 2))
    if volume_ok and body(c) >= max(avg * 0.15, c['c'] * 0.00001):
        if lower(c) >= body(c) * 2 and upper(c) <= body(c) * 0.4:
            found.append(('Бычий пинбар', 1, 2))
        elif upper(c) >= body(c) * 2 and lower(c) <= body(c) * 0.4:
            found.append(('Медвежий пинбар', -1, 2))
    if volume_ok and body(a) >= avg * 0.7 and body(b) <= avg * 0.5 and body(c) >= avg * 0.6:
        if a['c'] < a['o'] and c['c'] > c['o'] and c['c'] > (a['o'] + a['c']) / 2:
            found.append(('Утренняя звезда', 1, 3))
        elif a['c'] > a['o'] and c['c'] < c['o'] and c['c'] < (a['o'] + a['c']) / 2:
            found.append(('Вечерняя звезда', -1, 3))
    if volume_ok and all(body(x) >= avg * 0.55 for x in (a, b, c)):
        if all(x['c'] > x['o'] for x in (a, b, c)) and a['c'] < b['c'] < c['c']:
            found.append(('Три растущие свечи', 1, 1))
        elif all(x['c'] < x['o'] for x in (a, b, c)) and a['c'] > b['c'] > c['c']:
            found.append(('Три падающие свечи', -1, 1))
    if c['h'] > c['l'] and body(c) <= (c['h'] - c['l']) * 0.1:
        found.append(('Доджи (не сигнал)', 0, 0))
    return found


def zones(rows, price, a):
    width = max(a * 0.4, price * 0.0006)
    counts = {}
    for row in rows[-80:]:
        for value in (row['h'], row['l']):
            key = round(value / width)
            counts[key] = counts.get(key, 0) + 1
    above = sorted(((k * width, n) for k, n in counts.items()
                    if k * width > price + a * 0.25 and n >= 3),
                   key=lambda x: (-x[1], abs(x[0] - price)))[:3]
    below = sorted(((k * width, n) for k, n in counts.items()
                    if k * width < price - a * 0.25 and n >= 3),
                   key=lambda x: (-x[1], abs(x[0] - price)))[:3]
    return above, below


def fmt(value):
    return f'{value:,.0f}'.replace(',', ' ')


def label(d):
    return 'ВВЕРХ' if d > 0 else 'ВНИЗ' if d < 0 else 'БОКОВИК'


def gh_headers():
    return {'Authorization': 'Bearer ' + GH_TOKEN,
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28'}


def state_url():
    return 'https://api.github.com/repos/' + REPO + '/contents/' + STATE_PATH


def default_state():
    return {'predictions': [], 'stats': {}, 'sent': {}, 'last_regular_slot': None,
            'last_prediction': None}


def normalize_state(st):
    if not isinstance(st, dict):
        st = {}
    for name in ('predictions', 'stats', 'sent'):
        typ = list if name == 'predictions' else dict
        if not isinstance(st.get(name), typ):
            st[name] = typ()
    st.setdefault('last_regular_slot', None)
    st.setdefault('last_prediction', None)
    return st


def recompute_stats(state):
    stats = {}
    for p in state.get('predictions', []):
        for minutes in (30, 60):
            k = str(minutes)
            flag = 'correct_at_' + k
            if flag not in p:
                continue
            s = stats.setdefault(k, {'total': 0, 'correct': 0,
                                     'target_total': 0, 'target_hit': 0})
            s['total'] += 1
            s['correct'] += int(bool(p[flag]))
            if p.get('direction', 0) != 0:
                s['target_total'] += 1
                s['target_hit'] += int(bool(p.get('target_hit_at_' + k)))
    state['stats'] = stats


def load_state():
    if DRY:
        return default_state(), None
    if not GH_TOKEN or not REPO:
        raise RuntimeError('Missing GITHUB_TOKEN or GITHUB_REPOSITORY')
    try:
        obj = http_json(state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                        headers=gh_headers())
        raw = base64.b64decode(obj['content'].replace('\n', ''))
        return normalize_state(json.loads(raw.decode('utf-8'))), obj['sha']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # Missing state file on first launch is normal.
            return default_state(), None
        raise


def merge_predictions(remote, local):
    by_t = {}
    for p in remote + local:
        if not isinstance(p, dict) or 't' not in p:
            continue
        t = p['t']
        if t not in by_t:
            by_t[t] = dict(p)
            continue
        base = by_t[t]
        for k, v in p.items():
            if k.startswith(('correct_at_', 'target_hit_at_')) and k not in base:
                base[k] = v
        base['left'] = [m for m in (30, 60) if 'correct_at_' + str(m) not in base
                        and m in set(base.get('left', [30, 60])) | set(p.get('left', [30, 60]))]
    return sorted(by_t.values(), key=lambda p: p['t'])[-1000:]


def merge_states(remote, local):
    merged = normalize_state(dict(remote))
    merged['predictions'] = merge_predictions(merged['predictions'], local.get('predictions', []))
    sent = dict(merged['sent'])
    for k, v in local.get('sent', {}).items():
        sent[k] = max(sent.get(k, 0), v)
    merged['sent'] = sent
    for key in ('last_regular_slot', 'last_prediction'):
        a, b = merged.get(key), local.get(key)
        if b is not None and (a is None or int(b) > int(a)):
            merged[key] = b
    recompute_stats(merged)
    return merged


def save_state(state, sha):
    if DRY:
        return
    if not GH_TOKEN or not REPO:
        raise RuntimeError('Missing GitHub state credentials')
    current = state
    for attempt in range(3):
        data = json.dumps(current, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        payload = {'message': 'Update Ariina BTC state [skip ci]',
                   'content': base64.b64encode(data).decode('ascii'), 'branch': BRANCH}
        if sha:
            payload['sha'] = sha
        try:
            # GitHub Contents API REQUIRES PUT, not POST.
            http_json(state_url(), payload, gh_headers(), method='PUT')
            return
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or attempt == 2:
                raise
            obj = http_json(state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                            headers=gh_headers())
            remote = json.loads(base64.b64decode(obj['content'].replace('\n', '')).decode())
            current = merge_states(remote, current)
            sha = obj['sha']
    raise RuntimeError('Could not save state')


def evaluate(state, rows):
    by_end = {r['t'] + 900: r['c'] for r in rows}
    now = time.time()
    for p in state.get('predictions', []):
        left = []
        for minutes in p.get('left', [30, 60]):
            k = str(minutes)
            flag = 'correct_at_' + k
            if flag in p:
                continue
            end = p['t'] + minutes * 60
            if end not in by_end:
                if now < end + 3600:
                    left.append(minutes)
                continue
            actual = by_end[end]
            delta = actual / p['price'] - 1
            real = 1 if delta > 0.0008 else -1 if delta < -0.0008 else 0
            p[flag] = real == p.get('direction', 0)
            d = p.get('direction', 0)
            p['target_hit_at_' + k] = (actual >= p['target'] if d > 0 else
                                        actual <= p['target'] if d < 0 else False)
        p['left'] = left
    state['predictions'] = state.get('predictions', [])[-1000:]
    recompute_stats(state)


def report(r15, r1, r4, rd):
    price = r15[-1]['c']
    bar_end = r15[-1]['t'] + 900
    a = atr(r15)
    t15, t1, t4, td = trend(r15), trend(r1), trend(r4), trend(rd)
    closes = [r['c'] for r in r15]
    e12, e26, rs = ema(closes, 12), ema(closes, 26), rsi(closes)
    mom = (price / closes[-5] - 1) * 100
    vol = sum(r['v'] for r in r15[-4:])
    prev = sum(r['v'] for r in r15[-8:-4])
    ratio = vol / prev if prev else 1.0
    pats = patterns(r15)
    overheated = rs >= 70 or rs <= 30 or abs(price - e26) >= a * 2.2
    score = 2*t15 + 3*t1 + 3*t4 + td
    score += sum(d * strength for _, d, strength in pats)
    score += 1 if mom >= 0.25 else -1 if mom <= -0.25 else 0
    direction = 0
    if score >= 5 and t1 == 1 and t4 >= 0 and ratio >= 0.3:
        direction = 1
    elif score <= -5 and t1 == -1 and t4 <= 0 and ratio >= 0.3:
        direction = -1
    if overheated:
        direction = 0
    past = r15[-9:-1]
    support = min(x['l'] for x in past)
    resistance = max(x['h'] for x in past)
    target = price + direction * a * math.sqrt(3)
    if direction > 0:
        target = max(target, resistance + a * 0.2)
    elif direction < 0:
        target = min(target, support - a * 0.2)
    above, below = zones(r15, price, a)
    risks = []
    if overheated:
        risks.append('перегрев / растяжение')
    if ratio < 0.3:
        risks.append('очень низкий объём')
    if td * t4 == -1:
        risks.append('конфликт D1/H4')
    if t1 * t4 == -1:
        risks.append('конфликт H1/H4')
    now = datetime.now(MSK)
    lines = [
        'АРИИНА BTC | Toobit | v8.2 исправленная',
        f'{now:%d.%m %H:%M} МСК | свеча {datetime.fromtimestamp(bar_end, MSK):%d.%m %H:%M}',
        f'Цена: {price:,.2f} USDT',
        f'D1 {label(td)} | H4 {label(t4)} | H1 {label(t1)} | 15м {label(t15)}',
        f'ОСНОВНОЙ УКЛОН 30–60м: {label(direction)}',
        'Риск: ' + ('; '.join(risks) if risks else 'обычный'),
        f'Поддержка: {fmt(support)} | сопротивление: {fmt(resistance)}',
        f'RSI {rs:.1f} | EMA12 {fmt(e12)} | EMA26 {fmt(e26)} | ATR15м {a:.1f}',
        f'Изменение 1ч: {mom:+.2f}% | объём 1ч: {vol:.1f} ({ratio:.2f}x к прошлому часу)',
        'Паттерны: ' + ('; '.join(x[0] for x in pats) if pats else 'нет'),
        'ВОЗМОЖНЫЕ ЗОНЫ СТОПОВ (оценка по свечам):',
        'Выше: ' + (', '.join(f'{fmt(p)} ({n} кас.)' for p, n in above) if above else 'нет'),
        'Ниже: ' + (', '.join(f'{fmt(p)} ({n} кас.)' for p, n in below) if below else 'нет'),
    ]
    if price < support:
        lines.append('Цена НИЖЕ расчётной поддержки: диапазон уже нарушен.')
    elif price > resistance:
        lines.append('Цена ВЫШЕ расчётного сопротивления: диапазон уже нарушен.')
    if direction > 0:
        lines.append(f'Рост после закрепления выше {fmt(resistance)}; цель ≈ {fmt(target)}; отмена ниже {fmt(support)}')
    elif direction < 0:
        lines.append(f'Снижение после закрепления ниже {fmt(support)}; цель ≈ {fmt(target)}; отмена выше {fmt(resistance)}')
    else:
        lines.append(f'Боковик / неопределённость: ориентир {fmt(support)}–{fmt(resistance)}; ждать подтверждения.')
    lines.append('Сценарии: вверх при пробое сопротивления; вниз при пробое поддержки; иначе боковик.')
    lines.append('Реальные заявки и ликвидации не подключены. Не торговая команда.')
    strong = (direction != 0 and not overheated and ratio >= 1.2 and
              t1 == direction and t4 in (0, direction) and
              any(d == direction and strength >= 2 for _, d, strength in pats))
    return '\n'.join(lines), direction, strong, bar_end, price, target


def main():
    r15 = fetch_candles('15m', 900, 130)
    r1 = fetch_candles('1h', 3600)
    r4 = fetch_candles('4h', 14400)
    rd = fetch_candles('1d', 86400)
    state, sha = load_state()
    evaluate(state, r15)
    message, direction, strong, bar_end, price, target = report(r15, r1, r4, rd)
    now_ts = time.time()
    if now_ts - bar_end > MAX_AGE:
        print('Stale 15m analysis; no Telegram message')
        save_state(state, sha)
        return
    for minutes in (30, 60):
        s = state['stats'].get(str(minutes), {})
        n, correct = s.get('total', 0), s.get('correct', 0)
        nt, hits = s.get('target_total', 0), s.get('target_hit', 0)
        message += f'\nИстория {minutes}м: направления {correct}/{n}' if n else f'\nИстория {minutes}м: нет оценок'
        if nt:
            message += f'; цели на конечной свече {hits}/{nt}'
    slot = str(bar_end)
    slot_30 = bar_end // 1800
    due = state.get('last_regular_slot') != slot_30
    alert = strong and not due
    key = ('manual:' if MANUAL else 'regular:' if due else 'alert:') + slot
    sent = state.setdefault('sent', {})
    send_now = MANUAL or ((due or alert) and key not in sent)
    if not any(p.get('t') == bar_end for p in state['predictions']) and state.get('last_prediction') != slot:
        state['predictions'].append({'t': bar_end, 'price': price, 'target': target,
                                     'direction': direction, 'left': [30, 60]})
        state['last_prediction'] = slot
    cutoff = now_ts - 3 * 86400
    state['sent'] = {k: v for k, v in sent.items() if isinstance(v, (int, float)) and v >= cutoff}
    if send_now:
        prefix = 'РУЧНОЙ ЗАПУСК\n' if MANUAL else '⚠ ВНЕОЧЕРЕДНОЙ ПАТТЕРН\n' if alert else ''
        try:
            ok = telegram(prefix + message)
        except Exception as e:
            print('Telegram error:', e)
            ok = False
        if ok:
            state['sent'][key] = int(time.time())
            if due and not MANUAL:
                state['last_regular_slot'] = slot_30
    save_state(state, sha)
    if not send_now:
        print('15m analysis complete; notification not due')


if __name__ == '__main__':
    main()
