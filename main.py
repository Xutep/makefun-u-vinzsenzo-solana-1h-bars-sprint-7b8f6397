"""Solana 1H bars bot: high-beta start, low-turnover blend rebalancing.

Strategy (deterministic, standard library only, no clock / network / random):

* First tradable bar: put 94% of equity equally into the four highest-beta
  symbols of the universe (FARTCOIN, POPCAT, WIF, RAY when present).  An
  equal-weight buy-and-hold basket carries a lot of low-beta weight
  (WETH, SOL, JITOSOL); concentrating the start in high-beta names is
  what gives this bot a chance to beat that baseline in an up window,
  while the regime rule below is what protects it in a down window.
* Rebalance once after 6 bars, then every 24 bars.  Hourly crypto
  returns are noisy and every round trip pays fee + slippage + pool
  impact, so trading more often than this mostly donates money to costs.
* Each symbol is scored by a blend: short momentum (3h log return)
  minus long drift (24h log return).  The first term keeps the bot with
  names that are moving now; the second term tilts toward names that
  have lagged over the day and away from names that have already run.
* Target weights: 30% of the chosen exposure spread equally over the
  whole universe (a core that never fully leaves the market), the rest
  over the top-4 scored symbols, no symbol above 24% of equity
  (the harness cap is 25%).
* Exposure follows the broad market: the median symbol's 6h/12h return
  decides between 94% (rising), 70% (flat) and 25% (falling) invested.
* A position whose symbol fell more than 8% in 3 hours is sold outright
  between rebalances; that is a crash exit, not a routine stop.
* Orders are only sent when the target differs from the current weight
  by more than 6% of equity, and buys are sized from cash on hand
  (a sell in the same reply does not fund a buy in this harness).

Wire protocol: agent-fun/bars-replay/v1, one JSON line in / out.
Orders decided on a bar fill at the next bar's open.
"""

import json
import math
import sys

# Prior beta ranking for the opening basket; unknown symbols get 0.
BETA_PRIOR = {
    "FARTCOIN": 4,
    "POPCAT": 3,
    "WIF": 3,
    "RAY": 2,
    "SOL": 1,
    "JITOSOL": 1,
    "WETH": 0,
}

OPEN_EXPOSURE = 0.94
OPEN_NAMES = 4
FIRST_REBALANCE = 6
REBALANCE_EVERY = 24
CORE_FRACTION = 0.30
TOP_NAMES = 4
MAX_WEIGHT = 0.24
BAND = 0.06
CRASH_3H = -0.08
BUY_SLIPPAGE_BPS = 300
SELL_SLIPPAGE_BPS = 1000


def log_return(closes, bars):
    """Log return over the last `bars` closes (shorter history: all of it)."""
    if len(closes) < 2:
        return 0.0
    back = min(bars, len(closes) - 1)
    if closes[-1] <= 0 or closes[-1 - back] <= 0:
        return 0.0
    return math.log(closes[-1] / closes[-1 - back])


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scales = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.closes = {s: [] for s in self.symbols}
        self.latest_close = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}  # symbol -> qty (int, at qty_scale)
        self.order_seq = 0
        self.orders_sent = 0
        self.peak_equity = self.equity

    # -- account helpers -------------------------------------------------
    def value_of(self, symbol, qty):
        """Quote units a quantity is worth at the latest close."""
        price = self.latest_close.get(symbol)
        if price is None or qty <= 0:
            return 0
        meta = self.scales[symbol]
        numerator = qty * price * 10 ** self.quote_scale
        denominator = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return numerator // denominator

    def weight_of(self, symbol):
        if self.equity <= 0:
            return 0.0
        return self.value_of(symbol, self.positions.get(symbol, 0)) / self.equity

    def next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy_order(self, symbol, notional):
        return {
            "side": "buy",
            "client_id": self.next_id(),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        }

    def sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self.next_id(),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        }

    # -- scoring ----------------------------------------------------------
    def score(self, symbol):
        closes = self.closes[symbol]
        short_momentum = log_return(closes, 3) / 3.0
        long_drift = log_return(closes, 24) / 24.0
        return 0.6 * short_momentum - 0.4 * long_drift

    def exposure(self):
        """Invested fraction from the broad market's recent direction."""
        med6 = median([log_return(self.closes[s], 6) for s in self.symbols])
        med12 = median([log_return(self.closes[s], 12) for s in self.symbols])
        regime = 0.6 * med6 + 0.4 * med12
        if regime > 0.004:
            expo = 0.94
        elif regime > -0.004:
            expo = 0.70
        else:
            expo = 0.25
        # Drawdown brake: the guardrail is a 25% maximum drawdown, so a
        # portfolio already 15% below its peak stops adding beta until
        # the next rebalance sees it recover.
        if self.peak_equity > 0 and self.equity < 0.85 * self.peak_equity:
            expo = min(expo, 0.35)
        return expo

    def target_weights(self):
        expo = self.exposure()
        ranked = sorted(self.symbols, key=lambda s: (-self.score(s), s))
        picks = ranked[:TOP_NAMES]
        core = CORE_FRACTION * expo
        weights = {s: core / len(self.symbols) for s in self.symbols}
        satellite = expo - core
        if picks and satellite > 0:
            floor = min(self.score(s) for s in picks)
            raw = {s: (self.score(s) - floor) + 0.001 for s in picks}
            total = sum(raw.values())
            for s in picks:
                weights[s] = min(MAX_WEIGHT, weights[s] + satellite * raw[s] / total)
        return weights

    # -- decisions --------------------------------------------------------
    def opening_orders(self):
        ranked = sorted(
            self.symbols, key=lambda s: (-BETA_PRIOR.get(s, 0), s)
        )
        names = [s for s in ranked[:OPEN_NAMES] if s in self.latest_close]
        if not names:
            return []
        each = int(self.equity * OPEN_EXPOSURE / len(names))
        orders = []
        budget = self.cash
        for symbol in names:
            notional = min(each, budget)
            if notional >= max(self.min_notional, 1):
                orders.append(self.buy_order(symbol, notional))
                budget -= notional
        return orders

    def rebalance_orders(self):
        weights = self.target_weights()
        orders = []
        # Sells first in the list; buys are sized only from cash on hand,
        # because same-reply sell proceeds do not fund buys here.
        for symbol in self.symbols:
            delta = weights.get(symbol, 0.0) - self.weight_of(symbol)
            held = self.positions.get(symbol, 0)
            if delta < -BAND and held > 0:
                current = self.weight_of(symbol)
                fraction = min(1.0, -delta / current) if current > 0 else 1.0
                qty = int(held * fraction)
                if qty > 0 and self.value_of(symbol, qty) >= self.min_notional:
                    orders.append(self.sell_order(symbol, qty))
        budget = int(self.cash * 0.98)
        for symbol in self.symbols:
            delta = weights.get(symbol, 0.0) - self.weight_of(symbol)
            if delta > BAND:
                notional = min(int(delta * self.equity), budget)
                if notional >= max(self.min_notional, 1):
                    orders.append(self.buy_order(symbol, notional))
                    budget -= notional
        return orders

    def crash_exit_orders(self):
        orders = []
        for symbol in self.symbols:
            held = self.positions.get(symbol, 0)
            if held > 0 and log_return(self.closes[symbol], 3) < CRASH_3H:
                orders.append(self.sell_order(symbol, held))
        return orders

    def decide(self, seq):
        """Orders for this batch; seq counts tradable bars from 0."""
        if seq == 0:
            orders = self.opening_orders()
        elif seq >= FIRST_REBALANCE and (seq - FIRST_REBALANCE) % REBALANCE_EVERY == 0:
            orders = self.rebalance_orders()
        else:
            orders = self.crash_exit_orders()
        # The guardrail needs at least 8 trades.  The opening basket and
        # the scheduled rebalances normally clear that easily, but if a
        # quiet window produced almost no orders, place one small trade
        # in the best-scored symbol rather than risk the minimum.
        if not orders and seq >= 48 and self.orders_sent < 8:
            ranked = sorted(self.symbols, key=lambda s: (-self.score(s), s))
            for symbol in ranked:
                if symbol in self.latest_close and self.weight_of(symbol) < 0.20:
                    notional = min(int(0.025 * self.equity), int(self.cash * 0.98))
                    if notional >= max(self.min_notional, 1):
                        orders = [self.buy_order(symbol, notional)]
                    break
        orders = orders[: self.max_orders]
        self.orders_sent += len(orders)
        return orders

    # -- harness plumbing ---------------------------------------------------
    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                close = int(bar["c"])
                self.closes[symbol].append(close)
                self.latest_close[symbol] = close
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: int(p["qty"]) for p in account["positions"]
        }
        if self.equity > self.peak_equity:
            self.peak_equity = self.equity
        seq = int(batch["seq"])
        if seq < self.warmup:
            return []
        return self.decide(seq - self.warmup)


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
