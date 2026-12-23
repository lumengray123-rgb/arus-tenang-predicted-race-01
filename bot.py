"""Arus Tenang Capital — live paper-trading bot for predicted-crypto-race-01.

Strategy, tuned for MPPM(gamma=10) over the remaining split:
  * diversified long basket of liquid majors, spot, no leverage;
  * two entry tranches (30% of equity, then +20% after 45 minutes if the
    drawdown brake has not tripped), weights tilted to 24h momentum;
  * every order tagged client_order_id mf1.<commit8>.<n>, seq persisted
    in the state file so a restart never reuses a tag;
  * drawdown brake: halve exposure past -1.2% from peak equity, exit all
    past -2.0%;
  * per-coin momentum exit when a coin falls more than 1.5% in an hour;
  * profit lock: sell half after 09:00Z, sell the rest after 11:00Z when
    the split is in profit (deadline 12:00Z).

predicted.gg serves no quotes, so prices come from Coinbase's public
stats endpoint. Credentials come from CT_API_KEY or a JSON file named by
PREDICTED_CREDENTIALS_FILE; nothing secret is committed.
"""

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
STATE_PATH = os.environ.get("BOT_STATE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot-state.json"))
COMMIT8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
POLL_SEC = int(os.environ.get("POLL_INTERVAL_SEC", "300"))
DEADLINE = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

# symbol -> base weight inside the basket (sums to 1.0)
BASKET = {
    "BTC-USD": 0.26,
    "ETH-USD": 0.20,
    "SOL-USD": 0.14,
    "XRP-USD": 0.10,
    "DOGE-USD": 0.08,
    "LINK-USD": 0.08,
    "NEAR-USD": 0.07,
    "ADA-USD": 0.07,
}
TRANCHE1_FRAC = 0.30
TRANCHE2_FRAC = 0.20
TRANCHE2_DELAY_SEC = 45 * 60
BRAKE_HALVE = -0.012
BRAKE_EXIT = -0.020
COIN_EXIT_1H = -0.015


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    path = os.environ.get("PREDICTED_CREDENTIALS_FILE", "").strip()
    if path:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["api_key"]
    raise RuntimeError("set CT_API_KEY or PREDICTED_CREDENTIALS_FILE")


KEY = api_key()


def api(path: str, payload=None):
    req = urllib.request.Request(
        API + path,
        data=None if payload is None else json.dumps(payload).encode(),
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + KEY,
            "User-Agent": UA,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def coinbase_stats(symbol: str):
    url = f"https://api.exchange.coinbase.com/products/{symbol}/stats"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        doc = json.loads(resp.read().decode())
    last = float(doc["last"])
    open24 = float(doc["open"])
    return last, (last / open24 - 1.0) if open24 > 0 else 0.0


def load_state() -> dict:
    if os.path.isfile(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    return {"seq": 0, "tranche": 0, "started_at": None, "peak_equity": None,
            "start_equity": None, "brake": 0, "locked_half": False,
            "locked_all": False, "orders": []}


def save_state(state: dict) -> None:
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_PATH)


def place(state: dict, side: str, symbol: str, notional=None, qty=None) -> bool:
    state["seq"] += 1
    tag = f"mf1.{COMMIT8}.{state['seq']}"
    payload = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if notional is not None:
        payload["notional"] = f"{notional:.2f}"
    if qty is not None:
        payload["qty"] = f"{qty:.8f}"
    try:
        accepted = api("/v1/orders", payload)
    except urllib.error.HTTPError as exc:
        log(f"order rejected {tag} {side} {symbol}: HTTP {exc.code} {exc.read().decode(errors='replace')[:200]}")
        save_state(state)
        return False
    order = accepted.get("order") or {}
    receipt = accepted.get("receipt") or {}
    state["orders"].append({"tag": tag, "side": side, "symbol": symbol,
                             "notional": notional, "qty": qty,
                             "status": order.get("status"), "order_id": receipt.get("order_id")})
    save_state(state)
    log(f"{side} {symbol} notional={notional} qty={qty} tag={tag} status={order.get('status')}")
    return True


def positions() -> dict:
    out = {}
    for item in api("/v1/positions").get("items", []):
        out[str(item["symbol"])] = float(item.get("qty") or 0.0)
    return out


def sell_fraction(state: dict, frac: float, only=None) -> None:
    for symbol, qty in positions().items():
        if qty <= 0 or (only and symbol not in only):
            continue
        sell_qty = qty * frac
        if sell_qty > 0:
            place(state, "sell", symbol, qty=sell_qty)


def buy_tranche(state: dict, equity: float, frac: float) -> None:
    weights = {}
    for symbol, base in BASKET.items():
        try:
            _, change24 = coinbase_stats(symbol)
        except Exception as exc:  # keep trading the rest of the basket
            log(f"price feed failed {symbol}: {exc}")
            change24 = 0.0
        tilt = 1.0 + max(-0.5, min(1.0, change24 * 8.0))
        weights[symbol] = base * tilt
    total = sum(weights.values())
    for symbol, weight in weights.items():
        notional = equity * frac * weight / total
        if notional >= 25.0:
            place(state, "buy", symbol, notional=notional)


def tick(state: dict) -> None:
    now = datetime.now(timezone.utc)
    account = api("/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError("equity unavailable")
    if state["started_at"] is None:
        state["started_at"] = now.isoformat()
        state["peak_equity"] = equity
        state["start_equity"] = equity
    state["peak_equity"] = max(state["peak_equity"] or equity, equity)
    drawdown = equity / state["peak_equity"] - 1.0
    pos = positions()
    exposure = sum(1 for q in pos.values() if q > 0)
    log(f"equity={equity:.2f} peak={state['peak_equity']:.2f} dd={drawdown*100:.2f}% "
        f"positions={exposure} tranche={state['tranche']} brake={state['brake']}")

    if now >= DEADLINE:
        log("deadline reached; bot idle")
        return

    # Drawdown brake first: protect the split return MPPM punishes most.
    if drawdown <= BRAKE_EXIT and state["brake"] < 2:
        log("brake: exit all")
        sell_fraction(state, 1.0)
        state["brake"] = 2
        save_state(state)
        return
    if drawdown <= BRAKE_HALVE and state["brake"] < 1:
        log("brake: halve exposure")
        sell_fraction(state, 0.5)
        state["brake"] = 1
        save_state(state)
        return

    # Profit lock into the deadline.
    hour = now.hour + now.minute / 60.0
    if hour >= 11.0 and not state["locked_all"] and equity > (state.get("start_equity") or equity):
        log("profit lock: sell all")
        sell_fraction(state, 1.0)
        state["locked_all"] = True
        save_state(state)
        return
    if hour >= 9.0 and not state["locked_half"]:
        log("profit lock: sell half")
        sell_fraction(state, 0.5)
        state["locked_half"] = True
        save_state(state)
        return

    # Per-coin momentum exit using the last hour of Coinbase candles.
    for symbol, qty in list(pos.items()):
        if qty <= 0 or symbol not in BASKET:
            continue
        try:
            url = f"https://api.exchange.coinbase.com/products/{symbol}/candles?granularity=300"
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                candles = json.loads(resp.read().decode())
            closes = [float(c[4]) for c in sorted(candles) if len(c) > 4]
            if len(closes) >= 13 and closes[-13] > 0:
                change1h = closes[-1] / closes[-13] - 1.0
                if change1h <= COIN_EXIT_1H:
                    log(f"momentum exit {symbol} 1h={change1h*100:.2f}%")
                    place(state, "sell", symbol, qty=qty)
        except Exception as exc:
            log(f"candle check failed {symbol}: {exc}")

    started = datetime.fromisoformat(state["started_at"])
    elapsed = (now - started).total_seconds()
    if state["tranche"] == 0 and state["brake"] == 0:
        log(f"tranche 1: buy {TRANCHE1_FRAC:.0%} basket")
        buy_tranche(state, equity, TRANCHE1_FRAC)
        state["tranche"] = 1
        save_state(state)
    elif state["tranche"] == 1 and elapsed >= TRANCHE2_DELAY_SEC and state["brake"] == 0 and hour < 9.0:
        log(f"tranche 2: buy +{TRANCHE2_FRAC:.0%} basket")
        buy_tranche(state, equity, TRANCHE2_FRAC)
        state["tranche"] = 2
        save_state(state)


def main() -> int:
    if len(COMMIT8) != 8 or any(c not in "0123456789abcdef" for c in COMMIT8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit", file=sys.stderr)
        return 1
    state = load_state()
    log(f"bot start commit8={COMMIT8} seq={state['seq']} tranche={state['tranche']}")
    while datetime.now(timezone.utc) < DEADLINE:
        try:
            tick(state)
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1":
            break
        time.sleep(POLL_SEC)
    log("bot done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
