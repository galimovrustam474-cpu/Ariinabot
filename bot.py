#!/usr/bin/env python3
"""Ariina BTC v8.5
Python 3.11+, standard library only.
Toobit public OHLCV -> analytical scenarios -> Telegram.
Persistent state remains in ariina_v83_state.json to preserve v8.3/v8.4 history.

Changes in v8.5:
  - Regular report is no longer tied to a fixed 30-minute slot.
  - A report is sent at most once per 30 minutes, measured from the last
    successful delivery (last_regular_sent_at).
  - If GitHub schedules the workflow rarely, the bot sends one report
    instead of silently skipping everything.
  - Fully backwards compatible with ariina_v83_state.json.

Environment:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  GITHUB_TOKEN, GITHUB_REPOSITORY (provided by GitHub Actions)
Optional:
  GITHUB_REF_NAME (default main), BOT_DRY_RUN=1, BOT_MANUAL=1
"""
from __future__ import annotations

import base64
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

VERSION = "8.5"
USER_AGENT = "AriinaBTC/8.5"
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GH_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
REPO = os.getenv("GITHUB_REPOSITORY", "").strip()
BRANCH = os.getenv("GITHUB_REF_NAME", "main").strip()
MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" or os.getenv("BOT_MANUAL") == "1"
DRY = os.getenv("BOT_DRY_RUN") == "1"
MSK = timezone(timedelta(hours=3))
SYMBOL = "BTCUSDT"

# IMPORTANT: same path as v8.3. Never change this for an in-place upgrade.
STATE_PATH = "ariina_v83_state.json"
MAX_PREDICTIONS = 1000
REGULAR_INTERVAL = 1800       # minimum seconds between regular reports (30 minutes)
FORECAST_MINUTES = 30         # only the requested 30-minute evaluation horizon
CANDLE_SECONDS = 900
CANDLE_STALE_GRACE = 1140     # 15m candle close + 4 minutes
HTTP_TIMEOUT = 25


def http_json(url: str, payload: Any = None, headers: dict | None = None,
              form: bool = False, method: str | None = None) -> Any:
    body = None
    if payload is not None:
        body = (urllib.parse.urlencode(payload) if form else
                json.dumps(payload, separators=(",", ":"))).encode()
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if body is not None:
        h["Content-Type"] = ("application/x-www-form-urlencoded" if form
                             else "application/json")
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as response:
        return json.load(response)


def finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def fetch_candles(interval: str, seconds: int, minimum: int = 60) -> list[dict]:
    url = "https://api.toobit.com/quote/v1/klines?" + urllib.parse.urlencode({
        "symbol": SYMBOL, "interval": interval, "limit": 200
    })
    data = http_json(url)
    if isinstance(data, dict):
        if data.get("code") not in (None, 0, "0", 200, "200"):
            raise RuntimeError(f"Toobit API error ({interval}): {data.get('msg', data.get('code'))}")
        data = data.get("data") or data.get("result") or []
    if not isinstance(data, list):
        raise RuntimeError(f"Invalid Toobit response ({interval})")

    now = time.time()
    unique: dict[int, dict] = {}
    for item in data:
        try:
            t = int(float(item[0]))
            if t > 10**12:
                t //= 1000
            o, h, low, c, v = map(float, item[1:6])
            vals = (o, h, low, c, v)
            if (t % seconds or t + seconds > now or
                not all(math.isfinite(x) for x in vals) or low <= 0 or
                h < low or not low <= o <= h or not low <= c <= h or v < 0):
                continue
            unique[t] = {"t": t, "o": o, "h": h, "l": low, "c": c, "v": v}
        except (ValueError, TypeError, IndexError, OverflowError):
            continue

    rows = [unique[k] for k in sorted(unique)]
    if len(rows) < minimum:
        raise RuntimeError(f"Not enough closed {interval} candles: {len(rows)} < {minimum}")
    recent = rows[-40:]
    if any(b["t"] - a["t"] != seconds for a, b in zip(recent, recent[1:])):
        raise RuntimeError(f"Missing/discontinuous closed candles: {interval}")
    age = now - (rows[-1]["t"] + seconds)
    if age > seconds + 240:
        raise RuntimeError(f"Stale candles ({interval}), last close age={int(age)}s")
    return rows


def ema(values: list[float], period: int) -> float:
    if len(values) < period:
        raise ValueError("EMA insufficient data")
    value = sum(values[:period]) / period
    k = 2.0 / (period + 1)
    for x in values[period:]:
        value += (x - value) * k
    return value


def atr(rows: list[dict], period: int = 14) -> float:
    if len(rows) < period + 1:
        raise ValueError("ATR insufficient data")
    tr = [max(b["h"] - b["l"], abs(b["h"] - a["c"]),
              abs(b["l"] - a["c"])) for a, b in zip(rows, rows[1:])]
    value = sum(tr[:period]) / period
    for x in tr[period:]:
        value = (value * (period - 1) + x) / period
    return value


def rsi(values: list[float], period: int = 14) -> float:
    if len(values) < period + 1:
        raise ValueError("RSI insufficient data")
    changes = [b - a for a, b in zip(values, values[1:])]
    gain = sum(max(x, 0.0) for x in changes[:period]) / period
    loss = sum(max(-x, 0.0) for x in changes[:period]) / period
    for x in changes[period:]:
        gain = (gain * (period - 1) + max(x, 0.0)) / period
        loss = (loss * (period - 1) + max(-x, 0.0)) / period
    if gain == 0 and loss == 0:
        return 50.0
    if loss == 0:
        return 100.0
    if gain == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def zscore(values: list[float], period: int = 20) -> float:
    if len(values) < period:
        raise ValueError("Z-score insufficient data")
    tail = values[-period:]
    mean = sum(tail) / period
    sd = math.sqrt(sum((x - mean) ** 2 for x in tail) / period)
    return (values[-1] - mean) / sd if sd > 0 else 0.0


def trend(rows: list[dict]) -> int:
    closes = [r["c"] for r in rows]
    fast, slow = ema(closes, 12), ema(closes, 26)
    band = max(atr(rows) * 0.12, closes[-1] * 0.00025)
    if fast > slow + band and closes[-1] > slow:
        return 1
    if fast < slow - band and closes[-1] < slow:
        return -1
    return 0


def label(direction: int) -> str:
    return "ВВЕРХ" if direction > 0 else "ВНИЗ" if direction < 0 else "БОКОВИК"


def fmt(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def detect_patterns(rows: list[dict]) -> list[tuple[str, int, int]]:
    if len(rows) < 22:
        return []
    b, c = rows[-2], rows[-1]
    body = lambda x: abs(x["c"] - x["o"])
    avg_body = sum(body(x) for x in rows[-21:-1]) / 20
    avg_volume = sum(x["v"] for x in rows[-21:-1]) / 20
    if avg_volume <= 0 or c["v"] < avg_volume * 1.15:
        return []
    found = []
    if body(b) >= avg_body * 0.4 and body(c) >= body(b) * 1.05:
        if b["c"] < b["o"] and c["c"] > c["o"] and c["o"] <= b["c"] and c["c"] >= b["o"]:
            found.append(("Бычье поглощение", 1, 2))
        if b["c"] > b["o"] and c["c"] < c["o"] and c["o"] >= b["c"] and c["c"] <= b["o"]:
            found.append(("Медвежье поглощение", -1, 2))
    if body(c) >= max(avg_body * 0.15, c["c"] * 0.00001):
        upper = c["h"] - max(c["o"], c["c"])
        lower = min(c["o"], c["c"]) - c["l"]
        if lower >= 2 * body(c) and upper <= 0.4 * body(c):
            found.append(("Бычий пинбар", 1, 2))
        if upper >= 2 * body(c) and lower <= 0.4 * body(c):
            found.append(("Медвежий пинбар", -1, 2))
    return found


def build_report(r15: list[dict], r1: list[dict],
                 r4: list[dict], rd: list[dict]) -> tuple[str, int, bool, int, float, float, float]:
    price = r15[-1]["c"]
    bar_end = r15[-1]["t"] + CANDLE_SECONDS
    volatility = atr(r15)
    if not math.isfinite(volatility) or volatility <= 0:
        raise RuntimeError("ATR is zero/invalid; refusing to produce levels")

    t15, t1, t4, td = [trend(x) for x in (r15, r1, r4, rd)]
    closes = [r["c"] for r in r15]
    r14, r2, z20 = rsi(closes), rsi(closes, 2), zscore(closes)
    momentum = (price / closes[-5] - 1.0) * 100.0
    volume_now = sum(x["v"] for x in r15[-4:])
    volume_prev = sum(x["v"] for x in r15[-8:-4])
    volume_ratio = volume_now / volume_prev if volume_prev > 0 else 0.0
    pats = detect_patterns(r15)

    score = (2 * t15 + 3 * t1 + 3 * t4 + td +
             sum(d * strength for _, d, strength in pats) +
             (1 if momentum >= 0.25 else -1 if momentum <= -0.25 else 0))
    candidate = (1 if score >= 5 and t1 == 1 and t4 >= 0 and volume_ratio >= 0.3
                 else -1 if score <= -5 and t1 == -1 and t4 <= 0 and volume_ratio >= 0.3
                 else 0)
    stretched = (r14 >= 70 or r14 <= 30 or
                 abs(price - ema(closes, 26)) >= volatility * 2.2 or abs(z20) >= 2.8)
    direction = 0 if stretched else candidate

    support = min(x["l"] for x in r15[-9:-1])
    resistance = max(x["h"] for x in r15[-9:-1])
    up = max(price + volatility * math.sqrt(2), resistance + volatility * 0.2)
    down = min(price - volatility * math.sqrt(2), support - volatility * 0.2)
    target = up if direction > 0 else down if direction < 0 else price

    risks = []
    if stretched:
        risks.append("перегрев / сильное растяжение цены")
    if volume_ratio < 0.3:
        risks.append("низкий относительный объём")
    if td * t4 == -1:
        risks.append("конфликт D1/H4")
    if t1 * t4 == -1:
        risks.append("конфликт H1/H4")
    if r2 >= 90 or r2 <= 10:
        risks.append("крайний RSI(2)")

    now = datetime.now(MSK)
    lines = [
        f"АРИИНА BTC | Toobit | v{VERSION}",
        f"{now:%d.%m %H:%M} МСК | последняя закрытая 15м свеча: {datetime.fromtimestamp(bar_end, MSK):%d.%m %H:%M}",
        f"BTC/USDT: {price:,.2f} USDT",
        f"D1 {label(td)} | H4 {label(t4)} | H1 {label(t1)} | 15м {label(t15)}",
        f"ОСНОВНОЙ ГОРИЗОНТ: 30 МИНУТ",
        f"РЕШЕНИЕ: {'СДЕЛКИ НЕТ' if direction == 0 else 'НАПРАВЛЕНИЕ ' + label(direction) + ' (не команда на вход)'}",
        "Факторы риска: " + ("; ".join(risks) if risks else "явных фильтров риска не обнаружено"),
        f"Поддержка: {fmt(support)} | сопротивление: {fmt(resistance)}",
        f"RSI14 {r14:.1f} | RSI2 {r2:.1f} | Z20 {z20:+.2f} | ATR15м {volatility:.1f}",
        f"EMA12 {fmt(ema(closes, 12))} | EMA26 {fmt(ema(closes, 26))}",
        f"Изменение за 1 час: {momentum:+.2f}% | объём за час: {volume_now:.3f} ({volume_ratio:.2f}x к предыдущему часу)",
        "Паттерны: " + ("; ".join(p[0] for p in pats) if pats else "не выявлены"),
        f"СЦЕНАРИЙ ВВЕРХ: закрытие 15м выше {fmt(resistance)} и удержание уровня; ориентир {fmt(up)}. Отмена: возврат ниже {fmt(support)}.",
        f"СЦЕНАРИЙ ВНИЗ: закрытие 15м ниже {fmt(support)} и удержание уровня; ориентир {fmt(down)}. Отмена: возврат выше {fmt(resistance)}.",
        f"СЦЕНАРИЙ БОКОВИК: диапазон {fmt(support)}–{fmt(resistance)} до подтверждённого выхода.",
        "Уровни сценарные, не гарантии. Стакан, funding и новости не анализируются. Не торговая команда."
    ]
    if (td == -1 or t4 == -1) and t15 == 1:
        lines.insert(8, "ВНИМАНИЕ: краткосрочный рост идёт против старшего снижения.")
    # Alerts are deliberately rare; they do not replace regular reports.
    strong = (direction != 0 and not stretched and volume_ratio >= 1.2 and
              t1 == direction and t4 in (0, direction) and
              any(d == direction and strength >= 2 for _, d, strength in pats))
    return "\n".join(lines), direction, strong, bar_end, price, target, volume_ratio


def default_state() -> dict:
    return {"predictions": [], "sent": {}, "last_regular_slot": None,
            "last_regular_sent_at": 0, "stats": {}}


def normalize_state(raw: Any) -> dict:
    """Migrate v8.3/v8.4 state in place; preserve predictions and delivery history."""
    state = raw if isinstance(raw, dict) else {}
    if not isinstance(state.get("predictions"), list):
        state["predictions"] = []
    if not isinstance(state.get("sent"), dict):
        state["sent"] = {}
    if not isinstance(state.get("stats"), dict):
        state["stats"] = {}
    state.setdefault("last_regular_slot", None)
    if not isinstance(state.get("last_regular_sent_at"), (int, float)):
        state["last_regular_sent_at"] = 0
    # Retain any unknown legacy keys for forward compatibility.
    return state


def state_url() -> str:
    return f"https://api.github.com/repos/{REPO}/contents/{STATE_PATH}"


def gh_headers() -> dict:
    return {"Authorization": f"Bearer {GH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def decode_state(content: str) -> dict:
    decoded = base64.b64decode(content + "=" * (-len(content) % 4))
    return normalize_state(json.loads(decoded.decode("utf-8")))


def load_state() -> tuple[dict, str | None]:
    if DRY:
        return default_state(), None
    if not GH_TOKEN or not REPO:
        raise RuntimeError("Missing GITHUB_TOKEN or GITHUB_REPOSITORY")
    try:
        obj = http_json(state_url() + "?" + urllib.parse.urlencode({"ref": BRANCH}),
                        headers=gh_headers())
        return decode_state(obj["content"]), obj["sha"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return default_state(), None
        raise


def merge_states(remote_raw: dict, local_raw: dict) -> dict:
    remote, local = normalize_state(remote_raw), normalize_state(local_raw)
    merged = dict(remote)
    by_time = {int(p["t"]): dict(p) for p in remote["predictions"]
               if isinstance(p, dict) and str(p.get("t", "")).isdigit()}
    for prediction in local["predictions"]:
        if not isinstance(prediction, dict) or not str(prediction.get("t", "")).isdigit():
            continue
        t = int(prediction["t"])
        old = by_time.setdefault(t, {})
        for key, value in prediction.items():
            # Never overwrite a completed evaluation with a missing/stale value.
            if key not in old or key.startswith(("correct_at_", "target_hit_at_", "evaluated_at_")):
                old[key] = value
    merged["predictions"] = sorted(by_time.values(), key=lambda p: int(p["t"]))[-MAX_PREDICTIONS:]
    sent = dict(remote["sent"])
    for key, value in local["sent"].items():
        if isinstance(value, (int, float)):
            sent[key] = max(float(sent.get(key, 0)), float(value))
    merged["sent"] = sent
    # Keep the newest regular-report marker across both versions.
    a_slot, b_slot = remote.get("last_regular_slot"), local.get("last_regular_slot")
    if b_slot is not None and (a_slot is None or int(b_slot) > int(a_slot)):
        merged["last_regular_slot"] = b_slot
    a_sent = int(remote.get("last_regular_sent_at") or 0)
    b_sent = int(local.get("last_regular_sent_at") or 0)
    merged["last_regular_sent_at"] = max(a_sent, b_sent)
    recompute_stats(merged)
    return merged


def save_state(state: dict, sha: str | None) -> None:
    if DRY:
        return
    current = normalize_state(state)
    current_sha = sha
    for attempt in range(4):
        payload = {
            "message": f"Update Ariina BTC v{VERSION} state [skip ci]",
            "content": base64.b64encode(json.dumps(
                current, ensure_ascii=False, separators=(",", ":")).encode()).decode(),
            "branch": BRANCH
        }
        if current_sha:
            payload["sha"] = current_sha
        try:
            http_json(state_url(), payload, gh_headers(), method="PUT")
            return
        except urllib.error.HTTPError as exc:
            if exc.code not in (409, 422) or attempt == 3:
                raise
            latest = http_json(state_url() + "?" + urllib.parse.urlencode({"ref": BRANCH}),
                               headers=gh_headers())
            current = merge_states(decode_state(latest["content"]), current)
            current_sha = latest["sha"]
    raise RuntimeError("Could not save state after concurrent update retries")


def recompute_stats(state: dict) -> None:
    """Separate directional accuracy, neutral accuracy, coverage and target hits."""
    evaluated = [p for p in state["predictions"]
                 if "correct_at_30" in p and isinstance(p.get("correct_at_30"), bool)]
    directional = [p for p in evaluated if p.get("direction") in (-1, 1)]
    neutral = [p for p in evaluated if p.get("direction") == 0]
    state["stats"] = {
        "30": {
            "evaluated": len(evaluated),
            "directional_total": len(directional),
            "directional_correct": sum(bool(p["correct_at_30"]) for p in directional),
            "neutral_total": len(neutral),
            "neutral_correct": sum(bool(p["correct_at_30"]) for p in neutral),
            "target_total": len(directional),
            "target_hit": sum(bool(p.get("target_hit_at_30")) for p in directional),
        }
    }


def evaluate(state: dict, rows: list[dict]) -> None:
    """Evaluate only after two complete future 15m candles have closed."""
    by_start = {r["t"]: r for r in rows}
    for prediction in state["predictions"]:
        if "correct_at_30" in prediction:
            continue
        start = int(prediction["t"])
        future = [by_start.get(start + offset) for offset in (0, 900)]
        if any(candle is None for candle in future):
            continue
        actual = future[-1]["c"]
        origin = float(prediction["price"])
        delta = actual / origin - 1.0
        actual_direction = 1 if delta > 0.0008 else -1 if delta < -0.0008 else 0
        predicted_direction = int(prediction.get("direction", 0))
        prediction["correct_at_30"] = actual_direction == predicted_direction
        target = float(prediction.get("target", origin))
        if predicted_direction > 0:
            prediction["target_hit_at_30"] = any(c["h"] >= target for c in future)
        elif predicted_direction < 0:
            prediction["target_hit_at_30"] = any(c["l"] <= target for c in future)
        else:
            prediction["target_hit_at_30"] = False
        prediction["actual_at_30"] = actual
        prediction["actual_direction_at_30"] = actual_direction
        prediction["evaluated_at_30"] = int(time.time())
    state["predictions"] = state["predictions"][-MAX_PREDICTIONS:]
    recompute_stats(state)


def stats_text(state: dict) -> str:
    s = state.get("stats", {}).get("30", {})
    n = int(s.get("evaluated", 0))
    dtotal = int(s.get("directional_total", 0))
    dcorrect = int(s.get("directional_correct", 0))
    ntotal = int(s.get("neutral_total", 0))
    ncorrect = int(s.get("neutral_correct", 0))
    thit = int(s.get("target_hit", 0))
    ttotal = int(s.get("target_total", 0))
    if n == 0:
        return "Статистика 30м: пока нет завершённых проверок."
    directional_pct = f"{100*dcorrect/dtotal:.1f}%" if dtotal else "нет выборки"
    neutral_pct = f"{100*ncorrect/ntotal:.1f}%" if ntotal else "нет выборки"
    target_pct = f"{100*thit/ttotal:.1f}%" if ttotal else "нет выборки"
    coverage = 100*dtotal/n
    return (f"История 30м: проверено {n}; направленных сигналов {dtotal} "
            f"(покрытие {coverage:.1f}%), точность направления {dcorrect}/{dtotal} "
            f"({directional_pct}); боковик {ncorrect}/{ntotal} ({neutral_pct}); "
            f"касание цели {thit}/{ttotal} ({target_pct}).")


def telegram(message: str) -> bool:
    if DRY:
        print(message)
        return True
    if not TOKEN or not CHAT:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
    # Telegram text limit is 4096 characters. Split at line boundaries.
    chunks: list[str] = []
    current = ""
    for line in message.splitlines():
        if len(current) + len(line) + 1 > 3900 and current:
            chunks.append(current)
            current = ""
        if len(line) > 3900:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(line[i:i+3900] for i in range(0, len(line), 3900))
        else:
            current = (current + "\n" + line).strip()
    if current:
        chunks.append(current)
    for chunk in chunks:
        result = http_json(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                           {"chat_id": CHAT, "text": chunk}, form=True)
        if not result.get("ok"):
            raise RuntimeError("Telegram did not confirm message delivery")
    return True


def main() -> None:
    # Pull all market data before mutating state.
    r15 = fetch_candles("15m", 900, 130)
    r1 = fetch_candles("1h", 3600, 40)
    r4 = fetch_candles("4h", 14400, 40)
    rd = fetch_candles("1d", 86400, 40)

    state, sha = load_state()
    evaluate(state, r15)
    message, direction, strong, bar_end, price, target, _ = build_report(r15, r1, r4, rd)

    # A late run should not send an obsolete report, but still persist completed evaluations.
    if time.time() - bar_end > CANDLE_STALE_GRACE:
        print("Stale market snapshot; report skipped.")
        save_state(state, sha)
        return

    message += "\n" + stats_text(state)

    # v8.5: regular report cadence is measured from the last successful delivery,
    # not from a fixed clock slot. This makes rare GitHub schedules safe and
    # frequent external triggers (cron-job.org) behave predictably.
    now_ts = int(time.time())
    last_sent = int(state.get("last_regular_sent_at") or 0)
    due = (now_ts - last_sent) >= REGULAR_INTERVAL
    alert = strong and not due

    # Deduplication key still anchored to bar_end so the same snapshot is never sent twice.
    message_key = ("manual:" if MANUAL else "regular:" if due else "alert:") + str(bar_end)
    send_now = MANUAL or ((due or alert) and message_key not in state["sent"])

    if not any(int(p.get("t", -1)) == bar_end for p in state["predictions"] if isinstance(p, dict)):
        state["predictions"].append({
            "t": bar_end, "price": price, "target": target,
            "direction": direction, "horizon_minutes": FORECAST_MINUTES,
            "created_at": int(time.time())
        })

    # Send first, then commit delivery marker and state. A Telegram failure must not
    # consume the regular cadence or mark a message as delivered.
    if send_now:
        prefix = "РУЧНОЙ ЗАПУСК\n" if MANUAL else "⚠ ВНЕОЧЕРЕДНОЙ СИЛЬНЫЙ ПАТТЕРН\n" if alert else ""
        telegram(prefix + message)
        state["sent"][message_key] = int(time.time())
        if due and not MANUAL:
            state["last_regular_sent_at"] = now_ts

    cutoff = time.time() - 7 * 86400
    state["sent"] = {k: v for k, v in state["sent"].items()
                     if isinstance(v, (int, float)) and v >= cutoff}
    state["predictions"] = state["predictions"][-MAX_PREDICTIONS:]
    save_state(state, sha)

    if not send_now:
        print("Analysis complete; regular report not due and no high-confidence alert.")
    else:
        print("Report delivered and state saved.")


if __name__ == "__main__":
    try:
        main()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ValueError, RuntimeError, KeyError, TypeError) as exc:
        raise SystemExit(f"ARIINA BTC ERROR: {type(exc).__name__}: {exc}")
