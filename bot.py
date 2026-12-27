"""Nusantara Forex Desk: a low-leverage spot-forex bot for predicted.gg.

The bot runs on the entrant's own machine through the five forex trading
days of the race. Every cycle it reads hourly closes for six major pairs
from Kraken's public API (no key needed), blends a slow momentum signal
with a mean-reversion pull, and rebalances small target weights on
predicted.gg. It only ever sends ``asset_class: "fx"`` orders on
``<BASE>-<QUOTE>.MASSIVE_FX`` symbols, so no fill can land out of class.

Scoring is MPPM at gamma = 10, which punishes variance hard and puts a
liquidation on the floor, so the risk caps are deliberately modest:

* gross notional capped at 0.72x equity across six pairs (margin on the
  majors starts at 5%, so liquidation is effectively out of reach);
* one pair capped at 0.16x equity, one order at 0.08x equity, well
  inside the venue's 25%-of-equity single-order rule;
* a drawdown brake halves targets after a 2.5% peak-to-trough fall and
  flattens the book after 5%;
* no orders in the daily 4:55-5:15 pm New York rollover pause, at the
  weekend, or over the New Year closure (Dec 31 5:00 pm to Jan 3
  5:00 pm New York time);
* every race order is tagged ``mf1.<commit8>.<n>`` and the bot refuses
  to trade live until COMMIT8 names the submitted commit.

Each cycle plans at least two orders (a minimum-size nudge toward target
when every leg is already close), so a bot run every few hours through
the window clears the ten-fill gate with room to spare.

Environment:
    CT_API_KEY            predicted.gg agent API key (never committed)
    COMMIT8               first 8 hex chars of the submitted commit SHA
    PREDICTED_API_URL     optional API base override
    BOT_STATE             optional path for the counter/peak state file
    BOT_INTERVAL_SECONDS  loop interval, default 14400 (4 hours)

Usage:
    python3 bot.py --once            one rebalance cycle, then exit
    python3 bot.py --loop            rebalance every interval
    python3 bot.py --once --dry-run  print the plan, send no orders
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, time as day_time
from zoneinfo import ZoneInfo

API_BASE = os.environ.get("PREDICTED_API_URL",
                          "https://api.predicted.gg").rstrip("/")
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"
NEW_YORK = ZoneInfo("America/New_York")

# symbol on predicted.gg -> Kraken public pair for hourly closes.
PAIRS = {
    "EUR-USD.MASSIVE_FX": "EURUSD",
    "GBP-USD.MASSIVE_FX": "GBPUSD",
    "AUD-USD.MASSIVE_FX": "AUDUSD",
    "USD-JPY.MASSIVE_FX": "USDJPY",
    "USD-CAD.MASSIVE_FX": "USDCAD",
    "USD-CHF.MASSIVE_FX": "USDCHF",
}
GROSS_CAP = 0.72        # max total |notional|, fraction of equity
PAIR_CAP = 0.16         # max |notional| per pair, fraction of equity
ORDER_CAP = 0.08        # max single order, fraction of equity
STARTER = 0.05          # minimum leg, fraction of equity
MIN_TRADE_USD = 500.0   # smallest rebalance worth a fill
STEP = 0.01             # target weights quantised to 1% of equity
DEFAULT_INTERVAL = 4 * 60 * 60
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


# ---------------------------------------------------------------------------
# HTTP (standard library only)
# ---------------------------------------------------------------------------

def http_json(method: str, url: str, payload=None, api_key: str | None = None):
    """One JSON request, retried on transient failures.

    Retrying an order POST is safe: ``client_order_id`` is the venue's
    idempotency key, so a repeated send returns the first order instead
    of placing a second one. A truncated chunked body is recovered from
    the partial bytes when they already hold complete JSON.
    """
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(4):
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept-Encoding", "identity")
        request.add_header("User-Agent", "nusantara-forex-desk/1.0")
        if api_key:
            request.add_header("Authorization", "Bearer " + api_key)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
            return json.loads(raw) if raw else {}
        except http.client.IncompleteRead as error:
            try:
                return json.loads(error.partial)
            except Exception:
                last_error = error
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:400]
            if error.code not in (429, 502, 503, 504) or attempt == 3:
                raise RuntimeError(
                    f"{method} {url} -> HTTP {error.code}: {detail}") from error
            last_error = error
        except Exception as error:  # dropped connection, timeout, DNS
            last_error = error
            if attempt == 3:
                raise
        time.sleep(2 ** attempt)
    raise RuntimeError(f"{method} {url} failed: {last_error}")


def as_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Market hours (New York time)
# ---------------------------------------------------------------------------

def market_open(now: datetime | None = None) -> bool:
    """False at the weekend, in the rollover pause, and over New Year."""
    moment = (now or datetime.now(NEW_YORK)).astimezone(NEW_YORK)
    # New Year closure for this race: Dec 31 17:00 to Jan 3 17:00 NY.
    if (moment.month, moment.day) in ((12, 31), (1, 1), (1, 2)):
        if not (moment.month == 12 and moment.day == 31
                and moment.time() < day_time(17, 0)):
            return False
    if moment.month == 1 and moment.day == 3 and moment.time() < day_time(17, 0):
        return False
    weekday = moment.weekday()  # Monday = 0 ... Sunday = 6
    clock = moment.time()
    if weekday == 5:                       # Saturday: closed all day
        return False
    if weekday == 6 and clock < day_time(17, 0):   # Sunday before open
        return False
    if weekday == 4 and clock >= day_time(17, 0):  # Friday after close
        return False
    if day_time(16, 55) <= clock < day_time(17, 15):  # rollover pause
        return False
    return True


# ---------------------------------------------------------------------------
# Signals: momentum blended with mean reversion
# ---------------------------------------------------------------------------

def fetch_closes(kraken_pair: str, hours: int = 120) -> list[float]:
    """Hourly closes, oldest first; empty list on any feed failure."""
    since = int(time.time()) - hours * 3600
    url = f"{KRAKEN_OHLC}?pair={kraken_pair}&interval=60&since={since}"
    try:
        body = http_json("GET", url)
    except Exception as error:  # a dead feed must never crash the loop
        print(f"price feed {kraken_pair}: {error}", flush=True)
        return []
    result = body.get("result", {}) if isinstance(body, dict) else {}
    rows = []
    for key, value in result.items():
        if key != "last" and isinstance(value, list):
            rows = value
            break
    closes = [as_float(row[4]) for row in rows
              if isinstance(row, (list, tuple)) and len(row) > 4]
    return [price for price in closes if price > 0]


def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    weight = 2.0 / (span + 1)
    result = values[0]
    for value in values[1:]:
        result = weight * value + (1.0 - weight) * result
    return result


def hourly_vol(closes: list[float]) -> float:
    returns = [math.log(b / a) for a, b in zip(closes[-49:], closes[-48:])
               if a > 0 and b > 0]
    if len(returns) < 8:
        return 0.001
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / len(returns)
    # Floor the vol: forex majors can sit eerily quiet, and dividing by a
    # near-zero vol would turn noise into a maximum-conviction signal.
    return max(math.sqrt(variance), 0.0004)


def pair_score(closes: list[float]) -> float:
    """Signal in [-1, 1]: 65% trend following, 35% mean reversion.

    Momentum reads the EMA(12)/EMA(48) gap plus the 24h move, both in
    volatility units. Mean reversion fades a stretch away from the 48h
    mean. The blend keeps the bot with the trend on a real move and
    trims into it when price has run too far, too fast.
    """
    if len(closes) < 30:
        return 0.0
    vol = hourly_vol(closes)
    fast, slow = ema(closes, 12), ema(closes, 48)
    gap_z = math.log(fast / slow) / (vol * 6.0) if slow > 0 else 0.0
    day_ago = closes[-25] if len(closes) >= 25 else closes[0]
    momentum_z = math.log(closes[-1] / day_ago) / (vol * math.sqrt(24.0))
    window = closes[-48:]
    mean = sum(window) / len(window)
    stretch_z = math.log(closes[-1] / mean) / (vol * math.sqrt(12.0)) \
        if mean > 0 else 0.0
    blended = 0.45 * gap_z + 0.30 * momentum_z - 0.25 * stretch_z
    return max(-1.0, min(1.0, math.tanh(blended)))


def quantise(weight: float) -> float:
    # Floor toward zero, never round up: quantising must not push a
    # weight past a cap it was just scaled to fit.
    return math.copysign(math.floor(abs(weight) / STEP + 1e-9) * STEP, weight)


def target_weights(scores: dict[str, float], brake: float) -> dict[str, float]:
    """Signed target weights under the pair and gross caps.

    Every pair keeps at least a starter leg in its signal direction
    (long the base currency when the signal is exactly flat), so the
    first cycle opens all six legs and banks early fills. Stronger
    signals scale toward the pair cap; the brake scales everything.
    """
    weights: dict[str, float] = {}
    for symbol in PAIRS:
        score = scores.get(symbol, 0.0)
        if abs(score) < 0.08:
            weight = STARTER
        else:
            weight = math.copysign(
                STARTER + (PAIR_CAP - STARTER) * abs(score), score)
        weights[symbol] = quantise(
            max(-PAIR_CAP, min(PAIR_CAP, weight)) * brake)
    gross = sum(abs(w) for w in weights.values())
    if gross > GROSS_CAP:
        scale = GROSS_CAP / gross
        weights = {s: quantise(w * scale) for s, w in weights.items()}
    return weights


# ---------------------------------------------------------------------------
# predicted.gg account state, parsed defensively
# ---------------------------------------------------------------------------

def read_equity(api_key: str) -> float:
    """FX domain equity when the venue reports it, else account equity."""
    account = http_json("GET", API_BASE + "/v1/account", api_key=api_key)
    if isinstance(account, dict):
        for domain in account.get("domains", []):
            if isinstance(domain, dict) and domain.get("domain") == "fx":
                equity = as_float(domain.get("domain_equity"))
                if equity > 0:
                    return equity
    queue = [account]
    while queue:
        node = queue.pop(0)
        if isinstance(node, dict):
            for key in ("equity", "equity_usd", "account_equity",
                        "net_liquidation"):
                if key in node and as_float(node[key]) > 0:
                    return as_float(node[key])
            queue.extend(node.values())
        elif isinstance(node, list):
            queue.extend(node)
    raise RuntimeError("could not find equity in /v1/account response")


def read_positions(api_key: str) -> dict[str, float]:
    """Signed base-currency quantity per pair, for our six pairs only."""
    body = http_json("GET", API_BASE + "/v1/positions", api_key=api_key)
    if isinstance(body, dict):
        rows = body.get("items", body.get("positions", []))
    else:
        rows = body
    held: dict[str, float] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol", ""))
        if symbol not in PAIRS:
            continue
        qty = 0.0
        for key in ("qty", "quantity", "size", "position_qty", "net_qty"):
            if key in row:
                qty = as_float(row[key])
                break
        if str(row.get("side", "")).lower() in ("short", "sell") and qty > 0:
            qty = -qty
        held[symbol] = qty
    return held


def usd_value(symbol: str, qty: float, price: float) -> float:
    """USD notional of a position: base is USD for USD-XXX pairs."""
    base = symbol.split("-")[0]
    return qty if base == "USD" else qty * price


def qty_for_usd(symbol: str, usd: float, price: float) -> float:
    """Base-currency quantity for a USD notional, whole units.

    MASSIVE_FX pairs list ``qty_increment: 1``, so quantities are whole
    units of base currency, floored so an order never exceeds its cap.
    """
    base = symbol.split("-")[0]
    raw = abs(usd) if base == "USD" else abs(usd) / price
    return float(math.floor(raw))


# ---------------------------------------------------------------------------
# Local state: order counter and equity peak survive restarts
# ---------------------------------------------------------------------------

@dataclass
class State:
    counter: int = 0
    peak_equity: float = 0.0
    cycles: int = 0

    @classmethod
    def load(cls, path: str) -> "State":
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
            return cls(int(raw["counter"]), float(raw["peak_equity"]),
                       int(raw["cycles"]))
        except Exception:
            return cls()

    def save(self, path: str) -> None:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"counter": self.counter,
                       "peak_equity": self.peak_equity,
                       "cycles": self.cycles}, handle)
        os.replace(tmp, path)


def brake_factor(equity: float, peak: float) -> float:
    """1.0 normally, 0.5 after a 2.5% drawdown, 0.0 (flatten) after 5%."""
    if peak <= 0:
        return 1.0
    drawdown = 1.0 - equity / peak
    if drawdown >= 0.05:
        return 0.0
    if drawdown >= 0.025:
        return 0.5
    return 1.0


# ---------------------------------------------------------------------------
# One rebalance cycle
# ---------------------------------------------------------------------------

def plan_orders(weights, held, prices, equity):
    """Signed USD deltas per pair, honouring the per-order cap.

    Every leg whose delta clears MIN_TRADE_USD trades. If fewer than
    two legs clear it, the legs furthest from target still get a
    minimum-size nudge toward target, so each periodic cycle produces
    fills and the week clears the ten-fill gate with room to spare.
    """
    deltas: dict[str, float] = {}
    gaps: dict[str, float] = {}
    for symbol in PAIRS:
        price = prices.get(symbol, 0.0)
        if price <= 0:
            continue
        current = usd_value(symbol, held.get(symbol, 0.0), price)
        gap = weights.get(symbol, 0.0) * equity - current
        gaps[symbol] = gap
        cap = ORDER_CAP * equity
        delta = max(-cap, min(cap, gap))
        if abs(delta) >= MIN_TRADE_USD:
            deltas[symbol] = delta
    if len(deltas) < 2:
        ranked = sorted(gaps, key=lambda s: abs(gaps[s]), reverse=True)
        for symbol in ranked:
            if len(deltas) >= 2:
                break
            if symbol in deltas:
                continue
            gap = gaps[symbol]
            deltas[symbol] = math.copysign(MIN_TRADE_USD, gap if gap else 1.0)
    return deltas


def place_order(api_key: str, commit8: str, counter: int, symbol: str,
                delta_usd: float, price: float) -> dict:
    qty = qty_for_usd(symbol, delta_usd, price)
    if qty < 1:
        raise RuntimeError(f"{symbol} delta too small for one qty unit")
    order = {
        "client_order_id": f"mf1.{commit8}.{counter}",
        "symbol": symbol,
        "asset_class": "fx",
        "side": "buy" if delta_usd > 0 else "sell",
        "qty": str(int(qty)),
        "type": "market",
        "time_in_force": "gtc",
    }
    return http_json("POST", API_BASE + "/v1/orders", order, api_key=api_key)


def run_cycle(api_key: str, commit8: str, state: State, state_path: str,
              dry_run: bool) -> int:
    if not market_open() and not dry_run:
        print("forex market closed (New York hours); no orders sent",
              flush=True)
        return 0
    equity = read_equity(api_key)
    state.peak_equity = max(state.peak_equity, equity)
    brake = brake_factor(equity, state.peak_equity)
    closes = {symbol: fetch_closes(pair) for symbol, pair in PAIRS.items()}
    prices = {s: rows[-1] for s, rows in closes.items() if rows}
    if not prices:
        print("no price feed data this cycle; holding", flush=True)
        state.save(state_path)
        return 0
    scores = {s: pair_score(rows) for s, rows in closes.items()}
    weights = target_weights(scores, brake)
    held = read_positions(api_key)
    deltas = plan_orders(weights, held, prices, equity)
    state.cycles += 1
    print(
        f"cycle {state.cycles}: equity={equity:.2f} brake={brake} "
        f"scores={ {s.split('.')[0]: round(v, 3) for s, v in scores.items()} } "
        f"weights={ {s.split('.')[0]: round(v, 3) for s, v in weights.items()} } "
        f"deltas_usd={ {s.split('.')[0]: round(v, 2) for s, v in deltas.items()} }",
        flush=True,
    )
    sent = 0
    for symbol, delta in deltas.items():
        state.counter += 1
        if dry_run:
            print(f"  dry-run mf1.{commit8 or 'xxxxxxxx'}.{state.counter} "
                  f"{symbol} delta=${delta:.2f}", flush=True)
            continue
        try:
            answer = place_order(api_key, commit8, state.counter, symbol,
                                 delta, prices[symbol])
            order = answer.get("order", answer) \
                if isinstance(answer, dict) else {}
            print(f"  mf1.{commit8}.{state.counter} {symbol} "
                  f"delta=${delta:.2f} "
                  f"status={order.get('status', 'accepted')} "
                  f"filled={order.get('filled_qty', '?')}", flush=True)
            sent += 1
        except Exception as error:
            # One refused leg must not stop the others or the loop.
            print(f"  {symbol} order failed: {error}", flush=True)
    state.save(state_path)
    return sent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nusantara Forex Desk bot")
    parser.add_argument("--once", action="store_true",
                        help="one cycle, then exit")
    parser.add_argument("--loop", action="store_true",
                        help="run every interval until stopped")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan, send no orders")
    args = parser.parse_args(argv)

    api_key = os.environ.get("CT_API_KEY") \
        or os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is not set; refusing to run", file=sys.stderr)
        return 2
    if not args.dry_run and not COMMIT8_RE.match(commit8):
        # A missing or placeholder COMMIT8 would leave race orders
        # untagged; refuse rather than burn the tagged-order ratio.
        print("COMMIT8 must be the first 8 hex chars of the submitted "
              "commit; refusing to trade untagged", file=sys.stderr)
        return 2
    state_path = os.environ.get("BOT_STATE", "bot-state.json")
    state = State.load(state_path)
    interval = int(os.environ.get("BOT_INTERVAL_SECONDS", DEFAULT_INTERVAL))

    while True:
        try:
            run_cycle(api_key, commit8, state, state_path, args.dry_run)
        except Exception as error:
            print(f"cycle failed: {error}", flush=True)
            if not args.loop:
                return 1
        if not args.loop:
            return 0
        time.sleep(max(60, interval))


if __name__ == "__main__":
    sys.exit(main())
