"""Deterministic long-only rotation bot for hourly Solana bars.

Design (written for this entry):
- Cross-sectional momentum: each symbol is scored by a blend of its
  6h / 12h / 24h close-to-close returns (shorter windows weighted more,
  missing windows renormalised away so the bot can act early in a
  72-bar window with no warm-up).
- Regime scaling: exposure per name scales with market breadth (the
  share of symbols above their price ~24 bars ago), so the bot is
  mostly in cash in a broad downtrend -- where buy-and-hold bleeds --
  and near the 25% weight cap in a broad uptrend.
- Absolute filter: only symbols with a clearly positive blended score
  get full size. If none qualify, the two least-bad symbols are held
  at a small probe weight instead of sitting fully idle, which keeps
  the trade count above the guardrail minimum without betting the
  book on a falling market.
- Risk exits every bar: -2.5% from entry or -4% from the position's
  peak close forces a sale and an 8-bar cooldown for that symbol.
- Rebalance every 10 bars after an initial 6-bar observation period;
  trims only when a position is far above target, to avoid paying
  fees and slippage on churn. Fully deterministic: no clock, no
  randomness, no network, no environment reads.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

WINDOWS = ((0.45, 6), (0.35, 12), (0.20, 24))
TOP_K = 3
REBALANCE_EVERY = 10
FIRST_TRADE_BAR = 6
ENTRY_THRESHOLD = 0.003
PROBE_WEIGHT = 0.06
MAX_WEIGHT = 0.24
STOP_LOSS = -0.025
TRAILING_STOP = -0.04
COOLDOWN_BARS = 8
SLIPPAGE_BPS = 300

history = {}      # symbol -> list of closes (ints, protocol scale)
entry_price = {}  # symbol -> close when the position was first seen
peak_price = {}   # symbol -> highest close since entry
cooldown_until = {}  # symbol -> seq before which it may not re-enter
pending_target = None  # target weights whose buys wait one bar for sale proceeds


def score(closes):
    total = 0.0
    weight = 0.0
    for w, lookback in WINDOWS:
        if len(closes) > lookback:
            total += w * (closes[-1] / closes[-1 - lookback] - 1.0)
            weight += w
    if weight == 0.0:
        return None
    return total / weight


def breadth(symbols):
    up = 0
    counted = 0
    for sym in symbols:
        closes = history.get(sym, [])
        if len(closes) >= 2:
            ref = closes[-min(25, len(closes))]
            counted += 1
            if closes[-1] > ref:
                up += 1
    if counted == 0:
        return 0.5
    return up / counted


def on_batch(state, batch):
    global pending_target
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))

    # Track entry/peak prices for held positions from observed closes.
    for sym in list(entry_price):
        if sym not in state.positions:
            del entry_price[sym]
            peak_price.pop(sym, None)
    for sym in state.positions:
        close = state.close(sym)
        if close is None:
            continue
        if sym not in entry_price:
            entry_price[sym] = close
            peak_price[sym] = close
        elif close > peak_price[sym]:
            peak_price[sym] = close

    if state.warming_up:
        return []

    seq = state.seq - state.warmup_bars
    orders = []
    forced_sells = set()

    # Risk exits, checked every bar.
    for sym in sorted(state.positions):
        close = state.close(sym)
        if close is None or sym not in entry_price:
            continue
        from_entry = close / entry_price[sym] - 1.0
        from_peak = close / peak_price[sym] - 1.0
        if from_entry <= STOP_LOSS or from_peak <= TRAILING_STOP:
            forced_sells.add(sym)
            cooldown_until[sym] = state.seq + COOLDOWN_BARS

    is_rebalance = seq >= FIRST_TRADE_BAR and (seq - FIRST_TRADE_BAR) % REBALANCE_EVERY == 0
    if not is_rebalance:
        for sym in sorted(forced_sells):
            orders.append({
                "side": "sell",
                "symbol": sym,
                "qty": state.positions[sym].qty,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
        # Buys deferred from the last rebalance: sale proceeds have now
        # landed, so top up toward the remembered target weights.
        if pending_target:
            equity = state.equity
            cash = state.cash
            for sym in sorted(pending_target):
                if sym in forced_sells or cooldown_until.get(sym, -1) > state.seq:
                    continue
                held_value = 0
                if sym in state.positions:
                    held_value = state.value(sym, state.positions[sym].qty)
                want = int(pending_target[sym] * equity) - held_value
                amount = min(want, state.weight_room(sym), cash)
                if amount > 0.02 * equity and amount >= 1_000_000:
                    orders.append({
                        "side": "buy", "symbol": sym,
                        "notional_quote_units": amount,
                        "max_slippage_bps": SLIPPAGE_BPS,
                    })
                    cash -= amount
            pending_target = None
        return orders[: state.hello["caps"]["max_orders_per_bar"]]

    symbols = sorted(state.symbols)
    scores = {}
    for sym in symbols:
        s = score(history.get(sym, []))
        if s is not None:
            scores[sym] = s
    ranked = [
        sym for sym in sorted(scores, key=lambda s: (-scores[s], s))
        if cooldown_until.get(sym, -1) <= state.seq
    ]
    scale = 0.15 + 0.85 * breadth(symbols) ** 2
    strong = [sym for sym in ranked if scores[sym] > ENTRY_THRESHOLD][:TOP_K]
    if strong:
        target = {
            sym: min(MAX_WEIGHT, MAX_WEIGHT * scale * (1.0 + min(scores[sym], 0.05)))
            for sym in strong
        }
    else:
        target = {sym: PROBE_WEIGHT for sym in ranked[:2]}

    equity = state.equity
    # Sells first: forced exits, names leaving the target set, big trims.
    for sym in sorted(state.positions):
        qty = state.positions[sym].qty
        if sym in forced_sells or sym not in target:
            orders.append({
                "side": "sell", "symbol": sym, "qty": qty,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
        else:
            value = state.value(sym, qty)
            want = target[sym] * equity
            if value > 1.6 * want and value - want > 0.03 * equity:
                trim_qty = qty * int(value - want) // value
                if trim_qty > 0:
                    orders.append({
                        "side": "sell", "symbol": sym, "qty": trim_qty,
                        "max_slippage_bps": SLIPPAGE_BPS,
                    })

    # Buys: top up toward target weights, respecting cash and weight room.
    cash = state.cash
    for sym in sorted(target, key=lambda s: (-scores.get(s, 0.0), s)):
        if sym in forced_sells:
            continue
        held_value = 0
        if sym in state.positions:
            held_value = state.value(sym, state.positions[sym].qty)
        want = int(target[sym] * equity) - held_value
        room = state.weight_room(sym)
        amount = min(want, room, cash)
        if amount > 0.02 * equity and amount >= 1_000_000:
            orders.append({
                "side": "buy", "symbol": sym,
                "notional_quote_units": amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            cash -= amount

    # Remember the target so next bar can spend this bar's sale proceeds.
    pending_target = dict(target)
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
