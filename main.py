#!/usr/bin/env python3
"""BTC Ledger bot: guarded trend following against BTC.

Reads one candle line at a time on stdin and answers each with one JSON
decision line. The score rewards final BTC times one minus the worst
drawdown, so this bot trades rarely and small: it only buys the strongest
asset on a confirmed uptrend, exits on trend loss, a hard stop, or a
portfolio drawdown guard, and otherwise sits in BTC.
"""

import json
import sys

ASSETS = ("ETH", "SOL", "RAY")
START_PBTC = 10**12
QTY_PER_UNIT = 10**12
STEP_MS = 900_000
BUY_PCT = 20
SELL_PCT = 100
LAST_ENTRY_STEP = 278
FALLBACK_STEP = 60
COOLDOWN_STEPS = 16
PAUSE_STEPS = 32
GUARD_DRAWDOWN = 0.992
STOP_RATIO = 0.985
TREND_RETURN = 0.01


def value(qty, price):
    return qty * price // QTY_PER_UNIT


def after_fee(amount):
    return amount * 9970 // 10000


def ema(history, span):
    weight = 2.0 / (span + 1)
    result = float(history[0])
    for price in history[1:]:
        result += weight * (price - result)
    return result


def return_over(history, span):
    if len(history) <= span:
        return None
    return history[-1] / history[-1 - span] - 1.0


class Ledger:
    """The bot's own mirror of its account, rebuilt from the lines it sees.

    A pending order is applied when its asset's next line arrives, using
    that candle's open as the fill price. While an order is pending the
    bot holds on every other line, so this ledger matches the market at
    each decision.
    """

    def __init__(self):
        self.cash = START_PBTC
        self.qty = {asset: 0 for asset in ASSETS}
        self.latest = {}
        self.closes = {asset: [] for asset in ASSETS}
        self.pending = None
        self.pending_step = None
        self.first_t = None
        self.step = -1
        self.filled_trades = 0
        self.entry_price = None
        self.equity_peak = START_PBTC
        self.equity_now = START_PBTC

    def equity(self):
        total = self.cash
        for asset, qty in self.qty.items():
            if qty > 0 and asset in self.latest:
                total += value(qty, self.latest[asset])
        return total

    def held_asset(self):
        for asset, qty in self.qty.items():
            if qty > 0:
                return asset
        return None

    def observe(self, candle):
        asset = candle["asset"]
        if self.first_t is None:
            self.first_t = candle["t"]
        self.step = (candle["t"] - self.first_t) // STEP_MS
        if self.pending is not None and self.step > self.pending_step + 1:
            # The pending asset had no candle at the next step, so the
            # market rejected the order instead of filling it.
            self.pending = None
            self.pending_step = None
        if self.pending is not None and self.pending[0] == asset:
            _, side, amount = self.pending
            self.pending = None
            self.pending_step = None
            if side == "buy":
                qty = after_fee(amount) * QTY_PER_UNIT // candle["open"]
                if qty > 0:
                    self.cash -= amount
                    self.qty[asset] += qty
                    self.filled_trades += 1
                    self.entry_price = candle["open"]
            else:
                gross = value(amount, candle["open"])
                self.cash += after_fee(gross)
                self.qty[asset] -= amount
                self.filled_trades += 1
                if self.qty[asset] == 0:
                    self.entry_price = None
        self.latest[asset] = candle["close"]
        self.closes[asset].append(candle["close"])
        self.equity_now = self.equity()
        if self.equity_now > self.equity_peak:
            self.equity_peak = self.equity_now

    def place(self, candle, action):
        """Record a decision in the ledger; returns the action to send."""
        if action[0] == "hold" or self.pending is not None:
            return ("hold",)
        want = self.equity() * action[1] // 100
        if action[0] == "buy":
            if want > self.cash:
                return ("hold",)
            self.pending = (candle["asset"], "buy", want)
            self.pending_step = self.step
            return action
        left = self.qty[candle["asset"]]
        if left <= 0:
            return ("hold",)
        qty = want * QTY_PER_UNIT // candle["close"]
        if qty == 0:
            return ("hold",)
        self.pending = (candle["asset"], "sell", min(qty, left))
        self.pending_step = self.step
        return action


class GuardedTrend:
    """Buy the strongest confirmed uptrend at minimum size; guard the exit."""

    def __init__(self):
        self.cooldown_until = -1
        self.pause_until = -1
        self.fallback_asset = None
        self.fallback_step = None
        self.exit_after_fallback = False

    def decide(self, ledger, candle):
        if ledger.pending is not None:
            return ("hold",)
        if (
            self.exit_after_fallback
            and ledger.held_asset() is None
            and self.fallback_step is not None
            and ledger.step > self.fallback_step + 1
        ):
            # The fallback buy never filled (its asset missed the next
            # candle); forget it so the fallback can try again.
            self.exit_after_fallback = False
            self.fallback_asset = None
            self.fallback_step = None
        held = ledger.held_asset()
        if held is not None:
            return self._while_holding(ledger, candle, held)
        fallback = self._fallback(ledger, candle)
        if fallback is not None:
            return fallback
        if ledger.step < self.cooldown_until or ledger.step > LAST_ENTRY_STEP:
            return ("hold",)
        if self._entry_signal(ledger, candle):
            return ("buy", BUY_PCT)
        return ("hold",)

    def _while_holding(self, ledger, candle, held):
        if candle["asset"] != held:
            return ("hold",)
        if self.exit_after_fallback:
            self.exit_after_fallback = False
            self.cooldown_until = ledger.step + COOLDOWN_STEPS
            return ("sell", SELL_PCT)
        if ledger.equity_now < ledger.equity_peak * GUARD_DRAWDOWN:
            self.pause_until = ledger.step + PAUSE_STEPS
            self.cooldown_until = ledger.step + COOLDOWN_STEPS
            return ("sell", SELL_PCT)
        if ledger.entry_price and candle["close"] < ledger.entry_price * STOP_RATIO:
            self.cooldown_until = ledger.step + COOLDOWN_STEPS
            return ("sell", SELL_PCT)
        history = ledger.closes[candle["asset"]]
        if ema(history, 12) < ema(history, 36):
            self.cooldown_until = ledger.step + COOLDOWN_STEPS
            return ("sell", SELL_PCT)
        return ("hold",)

    def _fallback(self, ledger, candle):
        """Guarantee one filled trade: a brief minimum-size round trip."""
        if ledger.filled_trades > 0 or ledger.step < FALLBACK_STEP:
            return None
        if self.fallback_asset is None:
            best_asset, best_return = "ETH", None
            for asset in ASSETS:
                recent = return_over(ledger.closes[asset], 4)
                if recent is not None and (best_return is None or recent > best_return):
                    best_asset, best_return = asset, recent
            self.fallback_asset = best_asset
        if candle["asset"] == self.fallback_asset:
            self.exit_after_fallback = True
            self.fallback_step = ledger.step
            return ("buy", BUY_PCT)
        return None

    def _entry_signal(self, ledger, candle):
        if ledger.step < self.pause_until:
            return False
        history = ledger.closes[candle["asset"]]
        if len(history) < 37:
            return False
        if ema(history, 12) <= ema(history, 36):
            return False
        trend = return_over(history, 32)
        if trend is None or trend < TREND_RETURN:
            return False
        for asset in ASSETS:
            other = return_over(ledger.closes[asset], 32)
            if other is not None and other > trend:
                return False
        return True


def parse_candle(line):
    data = json.loads(line)
    return {
        "asset": data["asset"],
        "t": int(data["t"]),
        "open": int(data["open"]),
        "close": int(data["close"]),
    }


def render(action):
    if action[0] == "hold":
        return '{"action":"hold"}'
    return '{"action":"%s","pct":%d}' % (action[0], action[1])


def main():
    ledger = Ledger()
    strategy = GuardedTrend()
    out = sys.stdout
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            candle = parse_candle(line)
            if candle["asset"] not in ASSETS:
                raise ValueError("unknown asset")
        except Exception:
            out.write('{"action":"hold"}\n')
            out.flush()
            continue
        ledger.observe(candle)
        action = strategy.decide(ledger, candle)
        action = ledger.place(candle, action)
        out.write(render(action) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
