
"""Ariina BTC v8.2 repaired. Python standard library only.

Scheduled run every 15m; regular reports at closed :00/:30 candles;
strong alerts at :15/:45; manual dispatch always sends.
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
GH_TOKEN = os.getenv('GITHUB_TOKEN', '') or os.getenv('GH_TOKEN', '')
REPO = os.getenv('GITHUB_REPOSITORY', '')
BRANCH = os.getenv('GITHUB_REF_NAME', 'main')
MANUAL = os.getenv('GITHUB_EVENT_NAME') == 'workflow_dispatch' or os.getenv('BOT_MANUAL') == '1'
DRY = os.getenv('BOT_DRY_RUN') == '1'
MSK = timezone(timedelta(hours=3))
STATE_PATH = 'ariina_v82_state.json'
SYMBOL = 'BTCUSDT'
MAX_AGE = 1800
MAX_HISTORY = 1500


def http_json(url, payload=None, headers=None, form=False):
    body = None
    if payload is not None:
        body = (urllib.parse.urlencode(payload) if form else json.dumps(payload)).encode('utf-8')
    h = {'User-Agent': 'AriinaBTC/8.2-fixed', 'Accept': 'application/json'}
    if body is not None:
        h['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    if headers:
        h.update(headers)
    request = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response)


def telegram(message):
    if DRY:
        print('DRY RUN - Telegram message:\n' + message)
        return True
    if not TOKEN or not CHAT:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID')
    for i in range(0, len(message), 3900):
        answer = http_json('https://api.telegram.org/bot' + TOKEN + '/sendMessage',
                           {'chat_id': CHAT, 'text': message[i:i + 3900]}, form=True)
        if not answer.get('ok'):
            raise RuntimeError('Telegram sendMessage returned not ok')
    return True


def fetch_candles(interval, seconds, minimum=60):
    url = 'https://api.toobit.com/quote/v1/klines?' + urllib.parse.urlencode(
        {'symbol': SYMBOL, 'interval': interval, 'limit': 200})
    data = http_json(url)
    if isinstance(data, dict):
        if data.get('code') not in (None, 0, '0', 200, '200'):
            raise RuntimeError('Toobit error: ' + interval)
        data = data.get('data') or data.get('result') or []
    if not isinstance(data, list):
        raise RuntimeError('Invalid candle response: ' + interval)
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
        raise RuntimeError('Gaps in candles: ' + interval)
    if now - (rows[-1]['t'] + seconds) > seconds + 240:
        raise RuntimeError('Stale candles: ' + interval)
    return rows


def ema(values, n):
    if len(values) < n:
        raise ValueError('Not enough EMA values')
    result = sum(values[:n]) / n
    for x in values[n:]:
        result += (x - result) * 2 / (n + 1)
    return result


def atr(rows, n=14):
    if len(rows) < n + 1:
        raise ValueError('Not enough ATR candles')
    tr = [max(b['h'] - b['l'], abs(b['h'] - a['c']), abs(b['l'] - a['c']))
          for a, b in zip(rows, rows[1:])]
    result = sum(tr[:n]) / n
    for x in tr[n:]:
        result = (result * (n - 1) + x) / n
    return result


def rsi(values, n=14):
    if len(values) < n + 1:
        raise ValueError('Not enough RSI values')
    d = [b - a for a, b in zip(values, values[1:])]
    gain = sum(max(x, 0) for x in d[:n]) / n
    loss = sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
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
    if len(rows) < 21:
        return []
    a, b, c = rows[-3:]
    body = lambda x: abs(x['c'] - x['o'])
    upper = lambda x: x['h'] - max(x['o'], x['c'])
    lower = lambda x: min(x['o'], x['c']) - x['l']
    avg = sum(body(x) for x in rows[-21:-1]) / 20
    av = sum(x['v'] for x in rows[-21:-1]) / 20
    volume_ok = av > 0 and c['v'] >= av * 1.15
    p = []
    if volume_ok and body(b) >= avg * 0.4 and body(c) >= body(b) * 1.05:
        if b['c'] < b['o'] and c['c'] > c['o'] and c['o'] <= b['c'] and c['c'] >= b['o']:
            p.append(('Бычье поглощение', 1, 2))
        elif b['c'] > b['o'] and c['c'] < c['o'] and c['o'] >= b['c'] and c['c'] <= b['o']:
            p.append(('Медвежье поглощение', -1, 2))
    if volume_ok and body(c) >= max(avg * 0.15, c['c'] * 0.00001):
        if lower(c) >= body(c) * 2 and upper(c) <= body(c) * 0.4:
            p.append(('Бычий пинбар', 1, 2))
        elif upper(c) >= body(c) * 2 and lower(c) <= body(c) * 0.4:
            p.append(('Медвежий пинбар', -1, 2))
    if volume_ok and body(a) >= avg * 0.7 and body(b) <= avg * 0.5 and body(c) >= avg * 0.6:
        if a['c'] < a['o'] and c['c'] > c['o'] and c['c'] > (a['o'] + a['c']) / 2:
            p.append(('Утренняя звезда', 1, 3))
        elif a['c'] > a['o'] and c['c'] < c['o'] and c['c'] < (a['o'] + a['c']) / 2:
            p.append(('Вечерняя звезда', -1, 3))
    if volume_ok and all(body(x) >= avg * 0.55 for x in (a, b, c)):
        if all(x['c'] > x['o'] for x in (a, b, c)) and a['c'] < b['c'] < c['c']:
            p.append(('Три растущие свечи', 1, 1))
        elif all(x['c'] < x['o'] for x in (a, b, c)) and a['c'] > b['c'] > c['c']:
            p.append(('Три падающие свечи', -1, 1))
    if c['h'] > c['l'] and body(c) <= (c['h'] - c['l']) * 0.1:
        p.append(('Доджи (не сигнал)', 0, 0))
    return p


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
    for key, typ in [('predictions', list), ('stats', dict), ('sent', dict)]:
        if not isinstance(st.get(key), typ):
            st[key] = typ()
    st.setdefault('last_regular_slot', None)
    st.setdefault('last_prediction', None)
    return st


def recompute_stats(state):
    stats = {}
    for p in state.get('predictions', []):
        for minutes in (30, 60):
            key = str(minutes)
            flag = 'correct_at_' + key
            if flag not in p:
                continue
            s = stats.setdefault(key, {'total': 0, 'correct': 0,
                                        'target_total': 0, 'target_hit': 0})
            s['total'] += 1
            s['correct'] += int(bool(p[flag]))
            if p.get('direction', 0) != 0:
                s['target_total'] += 1
                s['target_hit'] += int(bool(p.get('target_hit_at_' + key, False)))
    state['stats'] = stats


def load_state():
    if DRY:
        return default_state(), None
    if not GH_TOKEN or not REPO:
        if os.getenv('GITHUB_ACTIONS') == 'true':
            raise RuntimeError(
                'GitHub Actions: missing GITHUB_TOKEN or GITHUB_REPOSITORY. '
                'Workflow must provide token, repository and contents: write'
            )
        try:
            with open(STATE_PATH, encoding='utf-8') as f:
                return normalize_state(json.load(f)), None
        except FileNotFoundError:
            return default_state(), None
    try:
        obj = http_json(state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                        headers=gh_headers())
        return normalize_state(json.loads(base64.b64decode(obj['content']).decode('utf-8'))), obj['sha']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return default_state(), None
        raise


def merge_predictions(remote_preds, local_preds):
    by_t = {}
    for p in list(remote_preds) + list(local_preds):
        t = p['t']
        if t not in by_t:
            by_t[t] = dict(p)
            continue
        old = by_t[t]
        for minutes in (30, 60):
            key = str(minutes)
            flag = 'correct_at_' + key
            target_flag = 'target_hit_at_' + key
            if flag not in old and flag in p:
                old[flag] = p[flag]
                if target_flag in p:
                    old[target_flag] = p[target_flag]
        old['left'] = [
            m for m in (30, 60)
            if 'correct_at_' + str(m) not in old
            and m in (
                set(old.get('left', [30, 60]))
                | set(p.get('left', [30, 60]))
            )
        ]
    return sorted(by_t.values(), key=lambda p: p['t'])[-MAX_HISTORY:]


def merge_states(remote, local):
    remote = normalize_state(dict(remote))
    local = normalize_state(dict(local))
    merged = dict(remote)
    merged['predictions'] = merge_predictions(remote['predictions'], local['predictions'])
    sent = dict(remote['sent'])
    for k, v in local['sent'].items():
        sent[k] = max(sent.get(k, 0), v)
    merged['sent'] = sent
    lr, ll = remote.get('last_regular_slot'), local.get('last_regular_slot')
    merged['last_regular_slot'] = (
        max(x for x in (lr, ll) if x is not None)
        if lr is not None or ll is not None else None
    )
    lp = [
        x for x in (
            remote.get('last_prediction'),
            local.get('last_prediction')
        )
        if x is not None
    ]
    merged['last_prediction'] = max(lp, key=int) if lp else None
    recompute_stats(merged)
    return merged


def save_state(state, sha):
    if DRY:
        return
    state = normalize_state(state)
    state['predictions'] = sorted(
        state['predictions'], key=lambda p: p['t']
    )[-MAX_HISTORY:]
    recompute_stats(state)
    data = json.dumps(
        state, ensure_ascii=False, separators=(',', ':')
    ).encode('utf-8')
    if not GH_TOKEN or not REPO:
        if os.getenv('GITHUB_ACTIONS') == 'true':
            raise RuntimeError(
                'Cannot save state: workflow must pass '
                'GITHUB_TOKEN and GITHUB_REPOSITORY'
            )
        with open(STATE_PATH, 'w', encoding='utf-8') as f:
            f.write(data.decode('utf-8'))
        return
    payload = {
        'message': 'Update Ariina BTC state [skip ci]',
        'content': base64.b64encode(data).decode('ascii'),
        'branch': BRANCH
    }
    if sha:
        payload['sha'] = sha
    for attempt in range(3):
        try:
            http_json(state_url(), payload, gh_headers())
            return
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or attempt == 2:
                raise
            obj = http_json(
                state_url() + '?' + urllib.parse.urlencode({'ref': BRANCH}),
                headers=gh_headers()
            )
            remote = json.loads(
                base64.b64decode(obj['content']).decode('utf-8')
            )
            state = merge_states(remote, state)
            payload['sha'] = obj['sha']
            payload['content'] = base64.b64encode(
                json.dumps(
                    state, ensure_ascii=False, separators=(',', ':')
                ).encode('utf-8')
            ).decode('ascii')


def evaluate(state, rows):
    by_end = {r['t'] + 900: r['c'] for r in rows}
    now = time.time()
    for p in state.get('predictions', []):
        pending = []
        for minutes in p.get('left', [30, 60]):
            key = str(minutes)
            if 'correct_at_' + key in p:
                continue
            end = p['t'] + minutes * 60
            if end not in by_end:
                pending.append(minutes)
                continue
            actual = by_end[end]
            delta = actual / p['price'] - 1
            real = 1 if delta > 0.0008 else -1 if delta < -0.0008 else 0
            p['correct_at_' + key] = (
                real == p.get('direction', 0)
            )
            if p.get('direction', 0) > 0:
                p['target_hit_at_' + key] = actual >= p['target']
            elif p.get('direction', 0) < 0:
                p['target_hit_at_' + key] = actual <= p['target']
        p['left'] = pending
        if pending and now > p['t'] + max(pending) * 60 + 86400:
            p['unverified'] = True
    state['predictions'] = sorted(
        state.get('predictions', []),
        key=lambda p: p['t']
    )[-MAX_HISTORY:]
    recompute_stats(state)


def report(r15, r1, r4, rd):
    price = r15[-1]['c']
    bar_end = r15[-1]['t'] + 900
    a = atr(r15)
    t15, t1, t4, td = (
        trend(r15), trend(r1), trend(r4), trend(rd)
    )
    closes = [r['c'] for r in r15]
    e12, e26, rs = (
        ema(closes, 12),
        ema(closes, 26),
        rsi(closes)
    )
    mom = (price / closes[-5] - 1) * 100
    vol = sum(r['v'] for r in r15[-4:])
    prev = sum(r['v'] for r in r15[-8:-4])
    ratio = vol / prev if prev else 1.0
    pats = patterns(r15)
    overheated = (
        rs >= 70 or rs <= 30
        or abs(price - e26) >= a * 2.2
    )
    score = 2 * t15 + 3 * t1 + 3 * t4 + 2 * td
    score += sum(d * strength for _, d, strength in pats)
    score += (
        1 if mom >= 0.25
        else -1 if mom <= -0.25
        else 0
    )
    direction = 0
    if (
        score >= 5 and t1 == 1
        and t4 >= 0 and td >= 0
        and ratio >= 0.3
    ):
        direction = 1
    elif (
        score <= -5 and t1 == -1
        and t4 <= 0 and td <= 0
        and ratio >= 0.3
    ):
        direction = -1

    past = r15[-9:-1]
    support = min(x['l'] for x in past)
    resistance = max(x['h'] for x in past)
    target = price + direction * a * math.sqrt(3)

    if direction > 0:
        target = max(target, resistance + a * 0.2)
    elif direction < 0:
        target = min(target, support - a * 0.2)

    above, below = zones(r15, price, a)
    risk = []
    if overheated:
        risk.append(
            'перегрев / растяжение; направление не отменено'
        )
    if ratio < 0.3:
        risk.append('очень низкий объём')
    if t1 * t4 == -1:
        risk.append('конфликт H1/H4')
    if td * t4 == -1:
        risk.append('конфликт D1/H4')

    lines = [
        'АРИИНА BTC | Toobit | v8.2 исправленная',
        (
            f'{datetime.now(MSK):%d.%m %H:%M} МСК | '
            f'свеча {datetime.fromtimestamp(bar_end, MSK):%d.%m %H:%M}'
        ),
        f'Цена: {price:,.2f} USDT',
        (
            f'D1 {label(td)} | H4 {label(t4)} | '
            f'H1 {label(t1)} | 15м {label(t15)}'
        ),
        f'ОСНОВНОЙ УКЛОН 30–60м: {label(direction)}',
        'Риск: ' + (
            '; '.join(risk) if risk else 'обычный'
        ),
        (
            f'Поддержка: {fmt(support)} | '
            f'сопротивление: {fmt(resistance)}'
        ),
        (
            f'RSI {rs:.1f} | EMA12 {fmt(e12)} | '
            f'EMA26 {fmt(e26)} | ATR15м {a:.1f}'
        ),
        (
            f'Изменение 1ч: {mom:+.2f}% | '
            f'объём 1ч: {vol:.1f} '
            f'({ratio:.2f}x к прошлому часу)'
        ),
        'Паттерны: ' + (
            '; '.join(x[0] for x in pats)
            if pats else 'нет'
        ),
        'ВОЗМОЖНЫЕ ЗОНЫ СТОПОВ (оценка по свечам):',
        'Выше: ' + (
            ', '.join(
                f'{fmt(p)} ({n} кас.)'
                for p, n in above
            ) if above else 'нет'
        ),
        'Ниже: ' + (
            ', '.join(
                f'{fmt(p)} ({n} кас.)'
                for p, n in below
            ) if below else 'нет'
        ),
    ]

    if direction > 0:
        lines.append(
            f'Рост после закрепления выше {fmt(resistance)}; '
            f'цель ≈ {fmt(target)}; '
            f'отмена ниже {fmt(support)}'
        )
    elif direction < 0:
        lines.append(
            f'Снижение после закрепления ниже {fmt(support)}; '
            f'цель ≈ {fmt(target)}; '
            f'отмена выше {fmt(resistance)}'
        )
    else:
        lines.append(
            f'Боковик: ориентир '
            f'{fmt(support)}–{fmt(resistance)}; '
            'пробой диапазона требует подтверждения.'
        )

    lines.append(
        'Сценарии: вверх при пробое сопротивления; '
        'вниз при пробое поддержки; иначе боковик.'
    )
    lines.append(
        'Реальные заявки и ликвидации не подключены. '
        'Не торговая команда.'
    )

    strong = (
        direction != 0
        and not overheated
        and ratio >= 1.2
        and t1 == direction
        and t4 in (0, direction)
        and td in (0, direction)
        and any(
            d == direction and strength >= 2
            for _, d, strength in pats
        )
    )
    return (
        '\n'.join(lines),
        direction,
        strong,
        bar_end,
        price,
        target
    )


def decide_notification(state, bar_end, strong, manual=False):
    slot = str(bar_end)
    sent = state.setdefault('sent', {})

    if manual:
        return 'manual', 'manual:' + slot

    if bar_end % 1800 == 0:
        key = 'regular:' + slot
        if (
            key not in sent
            and state.get('last_regular_slot')
            != bar_end // 1800
        ):
            return 'regular', key
        return None, None

    if strong:
        key = 'alert:' + slot
        if key not in sent:
            return 'alert', key

    return None, None


def main():
    r15 = fetch_candles('15m', 900, 130)
    r1 = fetch_candles('1h', 3600)
    r4 = fetch_candles('4h', 14400)
    rd = fetch_candles('1d', 86400)

    state, sha = load_state()
    evaluate(state, r15)

    message, direction, strong, bar_end, price, target = report(
        r15, r1, r4, rd
    )

    now_ts = time.time()
    if now_ts - bar_end > MAX_AGE:
        print(
            'Last closed 15m candle is stale. '
            'No Telegram message sent.'
        )
        save_state(state, sha)
        return

    for minutes in (30, 60):
        s = state['stats'].get(str(minutes), {})
        n = s.get('total', 0)
        correct = s.get('correct', 0)
        nt = s.get('target_total', 0)
        hits = s.get('target_hit', 0)

        if n:
            message += (
                f'\nИстория {minutes}м: '
                f'направления {correct}/{n}'
            )
        else:
            message += (
                f'\nИстория {minutes}м: нет оценок'
            )

        if nt:
            message += (
                f'; цели на конечной свече {hits}/{nt}'
            )

    slot = str(bar_end)

    if (
        state.get('last_prediction') != slot
        and not any(
            p.get('t') == bar_end
            for p in state['predictions']
        )
    ):
        state['predictions'].append({
            't': bar_end,
            'price': price,
            'target': target,
            'direction': direction,
            'left': [30, 60]
        })
        state['last_prediction'] = slot

    cutoff = now_ts - 3 * 86400
    state['sent'] = {
        k: v
        for k, v in state['sent'].items()
        if v >= cutoff
    }

    kind, key = decide_notification(
        state, bar_end, strong, MANUAL
    )

    if kind:
        prefix = (
            'РУЧНОЙ ЗАПУСК\n'
            if kind == 'manual'
            else '⚠ ВНЕОЧЕРЕДНОЙ ПАТТЕРН\n'
            if kind == 'alert'
            else ''
        )
        try:
            if telegram(prefix + message):
                state['sent'][key] = int(time.time())
                if kind == 'regular':
                    state['last_regular_slot'] = (
                        bar_end // 1800
                    )
        except Exception as e:
            print('Telegram error:', e)
    else:
        print(
            '15m analysis complete; notification not due'
        )

    save_state(state, sha)


if __name__ == '__main__':
    main()
