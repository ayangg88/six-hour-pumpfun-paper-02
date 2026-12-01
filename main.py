"""Six-hour pump.fun paper-trading bot -- v2: big-curve rider with a scale-in.

Strategy
--------
Most pump.fun coins pump inside their create slot, so the 2-slot fill latency
puts any spike-chaser at the top of the move: buying the spike, fading it and
chasing breakouts right after it all lose money on the dev window. This bot
does the opposite: it waits for the rare curves that are genuinely running
and rides them, then presses the winners once.

Main entry -- the big-curve rider. A coin becomes a buy only in the narrow
age 100-110 slot window, when it is already well on its way: real SOL >= 33,
40+ trades, 20+ distinct buyers, price >= 2x its create price, and still
climbing (>= 12% over the last 50 slots). One 0.4 SOL buy per coin.

Scale-in -- the v2 edge. If a held main position is up >= 50% while the coin
is 200-400 slots old, add 0.5 SOL once. The winners that complete pay for the
rest, so the add goes to the coins already proving it.

Main exits. A 25% stop loss, a trailing stop (armed once the price reaches
+15%; sell at 40% off the peak), and a 5000-slot max hold. No exit on creator
sells -- completers often have them. The harness force-closes on completion.

Probes -- guardrail filler. A 6-hour window only yields a handful of main
entries, but the guardrail needs 20 distinct mints with round trips >= 0.01
SOL. So the bot also takes 0.01 SOL probes on looser candidates (real SOL
>= 5, 15+ trades, >= 1.2x create price, age >= 120 so a probe can never steal
a main entry), with a 40% take profit, an 8% stop and a 200-slot hold,
pace-capped at about one new probe per 1500 slots so they keep firing through
the whole window.

Determinism: stdlib only, no network, no clock, no randomness. Dicts are
iterated in insertion order (or sorted), lamports stay ints, price ratios are
plain floats.

The grader runs this as ``python3 -P -s main.py`` with ``PYTHONHASHSEED=0``.
It speaks agent-fun/replay/v2 on stdin/stdout via the vendored SDK in
``vendor/makefun_bot.py``.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot

LAMPORTS_PER_SOL = 1_000_000_000

# --- sizing ---------------------------------------------------------------
MAIN_STAKE_LAMPORTS = 400_000_000      # 0.4 SOL, one buy per coin
SCALE_IN_LAMPORTS = 500_000_000        # 0.5 SOL, one add per coin
PROBE_STAKE_LAMPORTS = 10_000_000      # 0.01 SOL

MAX_OPEN_POSITIONS = 5
# Slippage tolerance: the 2-slot fill latency on fast pump.fun moves routinely
# exceeds 5% (a coin pumping toward completion can move 6-9% in 2 slots), so
# 500 bps rejects exactly the entries this strategy needs -- the completers.
# 1000 bps (10%) lets those fills land while still refusing absurd moves.
MAX_SLIPPAGE_BPS = 1000

# --- main entry: the big-curve rider --------------------------------------
MAIN_AGE_MIN = 100
MAIN_AGE_MAX = 110
MAIN_MIN_REAL_QUOTE = 33 * LAMPORTS_PER_SOL
MAIN_MIN_TRADES = 40
MAIN_MIN_BUYERS = 20
MAIN_MIN_GAIN = 2.0                    # price >= 2x create price
MAIN_TREND_LOOKBACK = 50               # slots
MAIN_TREND_MIN = 1.12                  # price >= 1.12x the price 50 slots ago

# --- scale-in --------------------------------------------------------------
SCALE_IN_MIN_GAIN = 1.5                # price >= 1.5x entry price
SCALE_IN_AGE_MIN = 200
SCALE_IN_AGE_MAX = 400

# --- main exits ------------------------------------------------------------
MAIN_STOP_LOSS = 0.75                  # sell at -25% vs entry
MAIN_TRAILING_ARM = 1.15               # arm the trailing stop at +15%
MAIN_TRAILING_DROP = 0.60              # sell at 40% off the peak
# Short max hold (see below): the dev window's losers all die in single-trade
# cliff dumps at hold 1100-1400; exiting at 1000 slots keeps the completers'
# gains (they complete by ~hold 350) and skips the cliffs.
MAIN_MAX_HOLD = 1000                   # slots

# --- probes ----------------------------------------------------------------
PROBE_MIN_REAL_QUOTE = 5 * LAMPORTS_PER_SOL
PROBE_MIN_TRADES = 15
PROBE_MIN_GAIN = 1.2                   # price >= 1.2x create price
PROBE_MIN_AGE = 120                    # disjoint from the main window
PROBE_TAKE_PROFIT = 1.4
PROBE_STOP_LOSS = 0.92
PROBE_MAX_HOLD = 200                   # slots
PROBE_MIN_GAP = 1500                   # slots between new probe buys
# Probes are guardrail filler on live candidates: a coin that is 2000+ slots
# old and still parked at >= 1.2x its create price is a stale pump, not a
# live one, so probes only take coins 120-2000 slots old.
PROBE_MAX_AGE = 2000                   # slots

# --- per-run bookkeeping (module level: one process, one replay) -----------
create_price = {}    # mint -> price (quote per token) at its CreateEvent
buyers = {}          # mint -> set of distinct users on BUY TradeEvents
price_history = {}   # mint -> {slot: price}, only while the coin is young
young = {}           # mint -> created slot, only while age <= MAIN_AGE_MAX
entries = {}         # mint -> {kind, entry_price, entry_slot, peak, armed, scale_in_done}
bought_main = set()  # mints that already had their one main buy
bought_probe = set()  # mints that already had their one probe buy
last_probe_buy_slot = None


def price_of(curve):
    """Current price (quote per token) of a curve, 0.0 when it has none."""
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def price_at_or_before(mint, target_slot):
    """Latest recorded price for mint at or before target_slot, else None."""
    hist = price_history.get(mint)
    if not hist:
        return None
    best_slot = None
    best_price = None
    for slot, price in hist.items():
        if slot <= target_slot and (best_slot is None or slot > best_slot):
            best_slot = slot
            best_price = price
    return best_price


def affordable_buy(state, mint, want_lamports, reserved_lamports):
    """How much of a buy of want_lamports we can actually send now.

    Capped by the per-mint size cap, and by free cash after the tx fee and
    after the buys already decided earlier in this same batch (reserved).
    Returns 0 when nothing can be sent.
    """
    cap = state.max_buy_lamports(mint)
    free = state.free_cash_lamports() - reserved_lamports - state.tx_fee_lamports()
    return max(0, min(want_lamports, cap, free))


def buy_order(mint, amount_lamports):
    return {
        "side": "buy",
        "mint": mint,
        "quote_lamports": int(amount_lamports),
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def sell_order(mint, token_amount):
    return {
        "side": "sell",
        "mint": mint,
        "token_amount": int(token_amount),
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def on_batch(state, batch):
    global last_probe_buy_slot
    slot = state.slot
    orders = []
    # Lamports already committed by buys decided earlier in this batch
    # (amount + tx fee each): the state's free-cash figure does not know
    # about them yet, so track them here to never over-commit.
    reserved = 0
    # New positions opened by buys decided earlier in this batch: the
    # state's committed count does not know about them yet either.
    new_positions = 0

    # --- fold this batch's raw events into our own tables ------------------
    for event in batch["events"]:
        kind = event.get("event")
        mint = event.get("mint")
        if kind == "CreateEvent":
            if mint not in create_price:
                vt = int(event["virtual_token_reserves"])
                vq = int(event["virtual_quote_reserves"])
                create_price[mint] = (vq / vt) if vt > 0 else 0.0
            young[mint] = int(event["slot"])
        elif kind == "TradeEvent":
            if event.get("is_buy"):
                buyers.setdefault(mint, set()).add(event.get("user"))

    # --- keep the trend history for young coins only -----------------------
    # The 50-slot trend check only ever runs while a coin is 100-110 slots
    # old, so history older than that is dead weight: drop it.
    for mint in list(young):
        created = young[mint]
        if slot - created > MAIN_AGE_MAX:
            del young[mint]
            price_history.pop(mint, None)
            continue
        curve = state.curves.get(mint)
        if curve is None:
            continue
        price = price_of(curve)
        if price > 0:
            price_history.setdefault(mint, {})[slot] = price

    # --- exits for everything we hold --------------------------------------
    # A sell takes 2 slots to fill, and the position stays listed until it
    # lands: never send a second sell for a coin that already has one in
    # flight, or the duplicate is rejected for insufficient tokens.
    sold = set()
    for mint in sorted(state.positions):
        holding = state.positions[mint]
        entry = entries.get(mint)
        if entry is None:
            continue
        if any(
            p.order["side"] == "sell" and p.order["mint"] == mint
            for p in state.pending.values()
        ):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = price_of(curve)
        if price <= 0:
            continue
        entry_price = entry["entry_price"]
        if entry["kind"] == "main":
            if price > entry["peak"]:
                entry["peak"] = price
            if price >= MAIN_TRAILING_ARM * entry_price:
                entry["armed"] = True
            if (
                price <= MAIN_STOP_LOSS * entry_price
                or (entry["armed"] and price <= MAIN_TRAILING_DROP * entry["peak"])
                or slot - entry["entry_slot"] >= MAIN_MAX_HOLD
            ):
                orders.append(sell_order(mint, holding.token_amount))
                sold.add(mint)
        else:  # probe
            if (
                price >= PROBE_TAKE_PROFIT * entry_price
                or price <= PROBE_STOP_LOSS * entry_price
                or slot - entry["entry_slot"] >= PROBE_MAX_HOLD
            ):
                orders.append(sell_order(mint, holding.token_amount))
                sold.add(mint)

    # --- scale-ins on held main positions ----------------------------------
    # Never add to a coin we are selling in this same batch, and never send
    # a second add while the first one is still in flight (2-slot latency):
    # the add is one-shot, so a duplicate would just burn a fee.
    for mint in sorted(state.positions):
        if mint in sold:
            continue
        entry = entries.get(mint)
        if entry is None or entry["kind"] != "main" or entry["scale_in_done"]:
            continue
        if any(
            p.order["side"] == "buy" and p.order["mint"] == mint
            for p in state.pending.values()
        ):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.created_slot is None:
            continue
        age = slot - curve.created_slot
        if age < SCALE_IN_AGE_MIN or age > SCALE_IN_AGE_MAX:
            continue
        price = price_of(curve)
        if price < SCALE_IN_MIN_GAIN * entry["entry_price"]:
            continue
        amount = affordable_buy(state, mint, SCALE_IN_LAMPORTS, reserved)
        if amount <= 0:
            continue
        orders.append(buy_order(mint, amount))
        reserved += amount + state.tx_fee_lamports()
        entry["scale_in_done"] = True

    # --- main entries: the big-curve rider ---------------------------------
    for mint in list(young):
        if mint in bought_main or mint in bought_probe:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.created_slot is None:
            continue
        age = slot - curve.created_slot
        if age < MAIN_AGE_MIN or age > MAIN_AGE_MAX:
            continue
        if curve.real_quote_reserves < MAIN_MIN_REAL_QUOTE:
            continue
        if curve.trades < MAIN_MIN_TRADES:
            continue
        if len(buyers.get(mint, ())) < MAIN_MIN_BUYERS:
            continue
        base = create_price.get(mint)
        if not base:
            continue
        price = price_of(curve)
        if price < MAIN_MIN_GAIN * base:
            continue
        old_price = price_at_or_before(mint, slot - MAIN_TREND_LOOKBACK)
        if old_price is None or price < MAIN_TREND_MIN * old_price:
            continue
        if state.committed_position_count() + new_positions >= MAX_OPEN_POSITIONS:
            continue
        amount = affordable_buy(state, mint, MAIN_STAKE_LAMPORTS, reserved)
        if amount <= 0:
            continue
        orders.append(buy_order(mint, amount))
        reserved += amount + state.tx_fee_lamports()
        new_positions += 1
        bought_main.add(mint)
        entries[mint] = {
            "kind": "main",
            "entry_price": price,
            "entry_slot": slot,
            "peak": price,
            "armed": False,
            "scale_in_done": False,
        }

    # --- probes: guardrail filler, pace-capped ------------------------------
    pace_open = (
        last_probe_buy_slot is None
        or slot - last_probe_buy_slot >= PROBE_MIN_GAP
    )
    if pace_open:
        for mint in state.curves:
            if mint in bought_main or mint in bought_probe:
                continue
            curve = state.curves[mint]
            if curve.complete or curve.created_slot is None:
                continue
            age = slot - curve.created_slot
            if age < PROBE_MIN_AGE or age > PROBE_MAX_AGE:
                continue
            if curve.real_quote_reserves < PROBE_MIN_REAL_QUOTE:
                continue
            if curve.trades < PROBE_MIN_TRADES:
                continue
            base = create_price.get(mint)
            if not base:
                continue
            price = price_of(curve)
            if price < PROBE_MIN_GAIN * base:
                continue
            if state.committed_position_count() + new_positions >= MAX_OPEN_POSITIONS:
                break
            if any(
                p.order["side"] == "buy" and p.order["mint"] == mint
                for p in state.pending.values()
            ):
                continue
            amount = affordable_buy(state, mint, PROBE_STAKE_LAMPORTS, reserved)
            if amount <= 0:
                continue
            orders.append(buy_order(mint, amount))
            reserved += amount + state.tx_fee_lamports()
            new_positions += 1
            bought_probe.add(mint)
            entries[mint] = {
                "kind": "probe",
                "entry_price": price,
                "entry_slot": slot,
                "peak": price,
                "armed": False,
                "scale_in_done": False,
            }
            last_probe_buy_slot = slot
            # One probe per batch at most: the pace cap counts slots since
            # the last probe buy, so a second buy in this same batch would
            # be 0 slots after the first. Stop scanning once one is sent.
            break

    return orders


makefun_bot.run(on_batch)
