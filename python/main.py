"""Selat Sunda Perps Desk — live bot for predicted-perps-week-01.

Runs on the entrant's own machine against https://api.predicted.gg.
Crypto perpetuals only (<BASE>-PERP.HYPERLIQUID, asset_class "crypto").

Strategy (fresh, written for this race):
- Universe BTC/ETH/SOL/XRP/HYPE perps, base weights 30/25/20/15/10.
- Direction per asset from blended momentum: 1h + 4h candle returns and
  the 24h mark-vs-prev-day move (Hyperliquid public API, no key).
  A deadband keeps weak signals flat; a sharp 15m counter-move against
  the 4h trend trims size (mean-reversion guard).
- Gross target scales with signal strength, capped near 1.6x equity,
  per-asset cap 0.60x. Orders are chunked at $50 so no single order
  approaches the 25%-of-equity cap and the tagged-order count stays high.
- Adverse funding above 0.01%/h cuts that asset's target by 30%.
- UTC-day risk rails (MPPM gamma=10 punishes big daily swings):
  profit lock +$350, trailing lock (arm +$200, keep 60% of peak),
  halve targets at -$200, hard stop -$350. A lock/stop flattens the
  book and halts re-entry until the next UTC day.
- Flatten and stop for good 20 minutes before the race deadline.
- Every race order is tagged mf1.<commit8>.<n> with a persistent,
  restart-safe counter. State and log live beside the bot.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HL = "https://api.hyperliquid.xyz/info"
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "00000000")
STATE_PATH = Path(os.environ.get("BOT_STATE", "bot-state.json"))
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)

UNIVERSE = [("BTC", 0.30), ("ETH", 0.25), ("SOL", 0.20), ("XRP", 0.15), ("HYPE", 0.10)]
GROSS_CAP = 1.60          # x equity, all assets together
ASSET_CAP = 0.60          # x equity, single asset
CHUNK = 50.0             # USD per order
MIN_DELTA = 150.0         # ignore smaller rebalances
POLL_SEC = 60
REBALANCE_SEC = 900
LOCK_PROFIT = 350.0
TRAIL_ARM = 200.0
TRAIL_KEEP = 0.60
HALVE_AT = -200.0
STOP_AT = -350.0
QTY_INCREMENT = {"BTC-PERP.HYPERLIQUID": 0.00001, "ETH-PERP.HYPERLIQUID": 0.0001,
                 "SOL-PERP.HYPERLIQUID": 0.01, "XRP-PERP.HYPERLIQUID": 1.0,
                 "HYPE-PERP.HYPERLIQUID": 0.01}


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, payload=None, key: str = ""):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": "selat-sunda-perps/1.0"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="GET" if payload is None else "POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode() or "{}")


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {"seq": 0, "day": "", "day_start_equity": 0.0, "peak_pnl": 0.0,
            "halted_day": "", "last_rebalance": 0.0, "done": False}


def save_state(st: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(STATE_PATH)


def market_snapshot() -> dict:
    """mark, 24h change, hourly funding per coin from Hyperliquid."""
    meta, ctxs = http_json(HL, {"type": "metaAndAssetCtxs"})
    out = {}
    for u, c in zip(meta["universe"], ctxs):
        mark = float(c.get("markPx") or 0)
        prev = float(c.get("prevDayPx") or 0)
        if mark > 0 and prev > 0:
            out[u["name"]] = {"mark": mark, "chg24": mark / prev - 1.0,
                              "funding": float(c.get("funding") or 0)}
    return out


def candle_return(coin: str, interval: str, bars: int) -> float:
    now_ms = int(time.time() * 1000)
    span = {"15m": 900_000, "1h": 3_600_000}[interval] * (bars + 1)
    rows = http_json(HL, {"type": "candleSnapshot", "req": {
        "coin": coin, "interval": interval,
        "startTime": now_ms - span, "endTime": now_ms}})
    closes = [float(r["c"]) for r in rows if float(r.get("c") or 0) > 0]
    if len(closes) < 2:
        return 0.0
    return closes[-1] / closes[0] - 1.0


def signal(coin: str, snap: dict) -> float:
    """Blended momentum in [-1, 1]; 0 inside the deadband."""
    r1 = candle_return(coin, "15m", 4)     # ~1h
    r4 = candle_return(coin, "1h", 4)      # ~4h
    r15 = candle_return(coin, "15m", 1)    # last ~15m
    score = 0.45 * r1 + 0.35 * r4 + 0.20 * snap["chg24"]
    # mean-reversion guard: sharp counter-move trims conviction
    if r4 != 0 and (r15 > 0) != (r4 > 0) and abs(r15) > 0.012:
        score *= 0.4
    if abs(score) < 0.0012:
        return 0.0
    return max(-1.0, min(1.0, score / 0.007))


def account_and_positions():
    acct = http_json(API + "/v1/account", key=KEY)
    equity = float(acct.get("equity") or 0)
    pos = {}
    doc = http_json(API + "/v1/positions", key=KEY)
    for item in doc.get("items", []):
        pos[str(item["symbol"])] = float(item.get("qty") or 0)
    return equity, pos


def place(st: dict, symbol: str, side: str, notional: float, price: float) -> bool:
    st["seq"] += 1
    oid = f"mf1.{COMMIT8}.{st['seq']}"
    order = {"client_order_id": oid, "symbol": symbol, "asset_class": "crypto",
             "side": side, "type": "market", "time_in_force": "gtc"}
    if side == "buy":
        order["notional"] = f"{notional:.2f}"
    else:
        inc = QTY_INCREMENT.get(symbol, 0.0001)
        qty = math.floor((notional / price) / inc) * inc
        order["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".") or "0"
    try:
        acc = http_json(API + "/v1/orders", order, key=KEY)
    except urllib.error.HTTPError as exc:
        log(f"REFUSED {side} ${notional:.0f} {symbol} {oid}: HTTP {exc.code} "
            f"{exc.read().decode(errors='replace')[:200]}")
        return False
    except Exception as exc:  # network blip: next cycle retries the delta
        log(f"ERROR {side} ${notional:.0f} {symbol} {oid}: {exc}")
        return False
    status = (acc.get("order") or {}).get("status", "accepted")
    log(f"{side.upper()} ${notional:.0f} {symbol} id={oid} status={status}")
    return True


def move_toward(st: dict, symbol: str, current_usd: float, target_usd: float,
                price: float, chunk: float = CHUNK) -> None:
    delta = target_usd - current_usd
    while abs(delta) >= MIN_DELTA:
        step = min(chunk, abs(delta))
        if not place(st, symbol, "buy" if delta > 0 else "sell", step, price):
            return
        delta -= math.copysign(step, delta)
        save_state(st)
        time.sleep(1)


def flatten(st: dict, pos: dict, snap: dict, why: str) -> None:
    log(f"FLATTEN ({why})")
    for coin, _ in UNIVERSE:
        symbol = f"{coin}-PERP.HYPERLIQUID"
        qty = pos.get(symbol, 0.0)
        price = snap.get(coin, {}).get("mark", 0)
        if qty != 0 and price > 0:
            move_toward(st, symbol, qty * price, 0.0, price, chunk=1000.0)


def main() -> int:
    if not KEY:
        log("CT_API_KEY missing")
        return 1
    st = load_state()
    log(f"start commit8={COMMIT8} gross_cap={GROSS_CAP}x chunk=${CHUNK:.0f} "
        f"lock=+${LOCK_PROFIT:.0f} stop=${STOP_AT:.0f}")
    while not st.get("done"):
        try:
            now = datetime.now(timezone.utc)
            equity, pos = account_and_positions()
            snap = market_snapshot()
            if equity <= 0:
                raise RuntimeError("equity unavailable")
            day = now.strftime("%Y-%m-%d")
            if st["day"] != day:
                st.update(day=day, day_start_equity=equity, peak_pnl=0.0)
                log(f"new UTC day {day} start_equity={equity:.2f}")
                save_state(st)
            pnl = equity - st["day_start_equity"]
            st["peak_pnl"] = max(st["peak_pnl"], pnl)

            if now >= DEADLINE.replace(minute=28):  # 23:28Z, 20m before lock
                flatten(st, pos, snap, "deadline")
                st["done"] = True
                save_state(st)
                log("done: flattened before deadline")
                break

            halted = st["halted_day"] == day
            reason = ""
            if pnl >= LOCK_PROFIT:
                reason = f"profit lock pnl={pnl:.2f}"
            elif st["peak_pnl"] >= TRAIL_ARM and pnl < st["peak_pnl"] * TRAIL_KEEP:
                reason = f"trailing lock peak={st['peak_pnl']:.2f} pnl={pnl:.2f}"
            elif pnl <= STOP_AT:
                reason = f"day stop pnl={pnl:.2f}"
            if reason and not halted:
                flatten(st, pos, snap, reason)
                st["halted_day"] = day
                save_state(st)
                halted = True

            if not halted and time.time() - st["last_rebalance"] >= REBALANCE_SEC:
                scale = 0.5 if pnl <= HALVE_AT else 1.0
                targets = {}
                gross = 0.0
                for coin, weight in UNIVERSE:
                    s = snap.get(coin)
                    if not s:
                        continue
                    sig = signal(coin, s)
                    frac = weight * GROSS_CAP * abs(sig) * scale
                    frac = min(frac, ASSET_CAP)
                    # adverse funding drags: longs pay positive funding
                    if sig > 0 and s["funding"] > 0.0001:
                        frac *= 0.7
                    if sig < 0 and s["funding"] < -0.0001:
                        frac *= 0.7
                    targets[coin] = math.copysign(frac * equity, sig) if sig else 0.0
                    gross += abs(targets[coin])
                if gross > GROSS_CAP * equity and gross > 0:
                    k = GROSS_CAP * equity / gross
                    targets = {c: v * k for c, v in targets.items()}
                log(f"rebalance equity={equity:.2f} day_pnl={pnl:.2f} scale={scale} "
                    + " ".join(f"{c}:{v:+.0f}" for c, v in targets.items()))
                for coin, target in targets.items():
                    symbol = f"{coin}-PERP.HYPERLIQUID"
                    price = snap[coin]["mark"]
                    current = pos.get(symbol, 0.0) * price
                    move_toward(st, symbol, current, target, price)
                st["last_rebalance"] = time.time()
                save_state(st)
        except Exception as exc:
            log(f"cycle error: {exc}")
        time.sleep(POLL_SEC)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
