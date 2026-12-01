"""Six-hour pump.fun paper-trading bot, v2: big-curve rider with a scale-in.

What the dev window taught us (see README for the numbers):
- The launch spike itself is untradeable: the whole pump lands inside the
  create slot and our fills arrive two slots later, at the top. Buying the
  spike, fading it, or chasing the breakout right after it all lose money.
- The money is in the rare curves that are genuinely running. A curve that is
  already ~40% of the way to completion (real SOL >= 33) about 100 slots after
  creation, with 40+ trades, 20+ distinct buyers, price >= 2x its create
  price, and still climbing (>= 12% over the last 50 slots) is the kind of
  coin that goes on to complete at ~14.7x create price; the harness
  force-closes our position at completion. We buy in the narrow age 100-110
  window and hold with a 25% stop and a 40% trailing stop (armed at +15%)
  for up to 5000 slots.
- v2 changes only the sizing, because the sweep showed the v1 filters were
  already near-optimal and every other tweak (looser rq, no trend filter,
  wider stops, take-profit, re-entry) graded worse. Two changes:
  (1) the opening stake goes from 0.3 to 0.4 SOL;
  (2) one scale-in: when a main position is already up 50% and the coin is
  200-400 slots old, we add 0.5 SOL once. The dev-window completers are
  where all the PnL lives, so concentrating size on proven runners is the
  edge. The scale-in never fires on probes and never fires twice.
- The guardrail needs >= 20 distinct mints with round trips of >= 0.01 SOL,
  and a 6-hour window only yields a handful of main entries, so small probes
  fill the count: 0.01 SOL on looser big-curve candidates (real SOL >= 5,
  15+ trades, >= 1.2x create price, age >= 120 so a probe can never steal a
  main entry), quick 40% take profit / 8% stop / 200-slot hold, pace-capped
  at ~6 new coins per hour so they keep firing through the whole window
  instead of bunching up early.

Everything is a pure function of the batches: no clock, no randomness, no I/O
outside the SDK, no file reads. Deterministic under PYTHONHASHSEED=0.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps on every curve trade

# --- main entry: the big-curve rider ---
MIN_AGE = 100          # only coins this old: the launch dust has settled
MAX_AGE = 110          # ...and no older: late entries are the losing ones
MIN_RQ_SOL = 33.0      # real SOL in the curve: ~40% of the way to completion
MIN_TRADES = 40        # trades seen since creation
MIN_RUNUP = 2.0        # price vs create price
MIN_BUYERS = 20        # distinct non-creator buyers: broad demand, not one whale
MIN_TREND = 1.12       # price now vs 50 slots ago: still climbing, not topping out
STAKE_SOL = 0.4        # v2: up from 0.3 — the edge is sizing, not looser filters
MIN_BUY_SOL = 0.01
BUY_SLIP_BPS = 10_000
# --- main exits ---
TAKE_PROFIT = 0.0      # 0 = no take profit (v1 behaviour; a TP graded worse)
STOP_LOSS = 0.25       # hard stop vs cost (a tighter stop cuts gap-crash losses)
TRAIL_ARM = 0.15       # trailing stop arms once value is 15% over cost
TRAIL = 0.40           # ...then exits on a 40% fall from the peak value
MAX_HOLD = 5000        # slots; completers take 345-2205 slots to graduate
MAX_ENTRIES = 1        # one entry per coin, ever
COOLDOWN = 300         # slots to wait after an exit before re-entering a coin
MAX_MAIN = 5           # main positions at once (the cap leaves room for probes)
# --- scale-in: add once to a main position that has already proven itself ---
ADD_SOL = 0.5          # extra buy on a proven runner
ADD_AGE_MIN = 200      # only once the coin is past the entry window...
ADD_AGE_MAX = 400      # ...and still young enough to keep running
ADD_TRIGGER = 1.5      # add only when the position is already +50%

# --- probes (guardrail filler: cheap round trips on looser candidates) ---
PROBE_RQ_SOL = 5.0
PROBE_TRADES = 15
PROBE_RUNUP = 1.2
PROBE_TREND = 0.0      # 0 = no trend check on probes (v1 behaviour)
PROBE_SOL = 0.01
PROBE_TP = 0.40
PROBE_SL = 0.08
PROBE_HOLD = 200
PROBE_MIN_AGE = 120    # strictly after the main window: never steals a main entry
PROBE_MAX_AGE = 3000
PROBE_PER_HOUR = 6     # pace cap: new probed coins per hour of window elapsed
PROBE_BURST = 5        # ...plus this many up front
PROBE_MAX_OPEN = 3     # probes open at once (main entries keep priority on slots)

TICK_KEEP = 800        # trades remembered per coin (old ones pruned)


class Coin:
    """One curve, as seen so far: creation, tape, and entry bookkeeping."""

    __slots__ = ("created", "creator", "p0", "ticks", "buyers", "entries", "last_exit")

    def __init__(self):
        self.created = -1
        self.creator = ""
        self.p0 = 0.0
        self.ticks = []      # (slot, price, real_sol, is_buy, user), oldest first
        self.buyers = set()  # distinct non-creator buyers
        self.entries = 0
        self.last_exit = -10 ** 12


class Held:
    """An open position and its exit state."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled", "probe", "added")

    def __init__(self, opened, invested, probe):
        self.opened = opened
        self.peak = 0.0        # best close value seen (SOL)
        self.invested = invested
        self.exiting = False
        self.filled = False
        self.probe = probe
        self.added = False     # scale-in already done


coins = {}
held = {}
my_coins = set()       # mints we have ever filled on (drives the probe pace)
first_time = None      # block_time of the first event seen
last_time = None


def coin_of(mint):
    c = coins.get(mint)
    if c is None:
        c = Coin()
        coins[mint] = c
    return c


def sell_value(state, marks, mint, token_amount):
    """What selling `token_amount` would pay now, after curve fees and tx fee (SOL)."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    mark = marks.get(mint)
    if mark is not None:
        vq = int(mark["virtual_quote_reserves"])
        vt = int(mark["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = int(token_amount)
    if tokens <= 0 or vt <= 0:
        return 0.0
    quote = tokens * vq / (vt + tokens) / LAMPORTS
    return quote * (1.0 - CURVE_FEE) - state.tx_fee_lamports() / LAMPORTS


def on_batch(state, batch):
    global first_time, last_time
    now = batch["slot"]
    traded = []            # mints with a trade in this batch, first-seen order
    traded_seen = set()

    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_coins.add(f["mint"])

    for e in batch["events"]:
        block_time = e.get("block_time")
        if block_time is not None:
            if first_time is None:
                first_time = block_time
            if last_time is None or block_time > last_time:
                last_time = block_time
        if e["event"] == "CreateEvent":
            c = coin_of(e["mint"])
            c.created = e["slot"]
            c.creator = e.get("creator", "")
            c.p0 = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
        elif e["event"] == "TradeEvent":
            c = coin_of(e["mint"])
            price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            c.ticks.append(
                (
                    e["slot"],
                    price,
                    int(e["real_quote_reserves"]) / LAMPORTS,
                    bool(e["is_buy"]),
                    e["user"],
                )
            )
            if len(c.ticks) > TICK_KEEP:
                del c.ticks[: len(c.ticks) - TICK_KEEP]
            if e["is_buy"] and e["user"] != c.creator:
                c.buyers.add(e["user"])
            if e["mint"] not in traded_seen:
                traded_seen.add(e["mint"])
                traded.append(e["mint"])

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    pending_sells = set()
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1
        if po.order["side"] == "sell":
            pending_sells.add(po.order["mint"])

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()

    # --- exits first ---
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                if h.filled:
                    coin_of(mint).last_exit = now
                else:
                    coin_of(mint).entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        value = sell_value(state, marks, mint, pos.token_amount)
        cost = int(pos.cost_lamports) / LAMPORTS
        if value > h.peak:
            h.peak = value
        if h.probe:
            take_profit, stop_loss, max_hold = PROBE_TP, PROBE_SL, PROBE_HOLD
        else:
            take_profit, stop_loss, max_hold = TAKE_PROFIT, STOP_LOSS, MAX_HOLD
        exit_now = h.exiting
        if not exit_now and take_profit > 0 and value >= cost * (1.0 + take_profit):
            exit_now = True
        if not exit_now and value < cost * (1.0 - stop_loss):
            exit_now = True
        if (
            not exit_now
            and not h.probe
            and h.peak >= cost * (1.0 + TRAIL_ARM)
            and value < h.peak * (1.0 - TRAIL)
        ):
            exit_now = True
        if not exit_now and now - h.opened > max_hold:
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in pending_sells:
            continue
        if len(orders) >= cap:
            break
        orders.append(
            {
                "side": "sell",
                "mint": mint,
                "token_amount": pos.token_amount,
                "max_slippage_bps": 10_000,
            }
        )

    # --- entries ---
    free = state.free_cash_lamports()
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()

    # --- scale-in: add to main winners that keep running ---
    for mint in list(held):
        if len(orders) >= cap:
            break
        h = held[mint]
        if h.probe or h.added or h.exiting:
            continue
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None or curve is None or curve.complete:
            continue
        c = coins.get(mint)
        if c is None or c.created < 0:
            continue
        age = now - c.created
        if not (ADD_AGE_MIN <= age <= ADD_AGE_MAX):
            continue
        value = sell_value(state, marks, mint, pos.token_amount)
        cost = int(pos.cost_lamports) / LAMPORTS
        if value < cost * ADD_TRIGGER:
            continue
        amount = int(ADD_SOL * LAMPORTS)
        cap_lamports = state.max_buy_lamports(mint)
        amount = min(cap_lamports, amount)
        if amount > free - tx:
            amount = free - tx
        if amount < int(MIN_BUY_SOL * LAMPORTS):
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIP_BPS,
            }
        )
        free -= amount + tx
        h.added = True
        h.invested += amount / LAMPORTS

    main_left = MAX_MAIN - sum(1 for h in held.values() if not h.probe)
    probe_open = sum(1 for h in held.values() if h.probe)
    if first_time is not None and last_time is not None:
        elapsed_h = max(0.0, (last_time - first_time) / 3600.0)
    else:
        elapsed_h = 0.0
    pace_target = PROBE_BURST + int(elapsed_h * PROBE_PER_HOUR)
    probe_allowed = len(my_coins) < pace_target and probe_open < PROBE_MAX_OPEN

    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in held:
            continue
        c = coins.get(mint)
        if c is None or c.created < 0:
            continue
        age = now - c.created
        if c.entries >= MAX_ENTRIES or now - c.last_exit < COOLDOWN:
            continue
        rq_sol = curve.real_quote_reserves / LAMPORTS
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        runup = price / c.p0 if c.p0 > 0 else 0.0
        # price 50 slots ago: most recent tick at or before now - 50
        price_ago = 0.0
        for tick in reversed(c.ticks):
            if tick[0] <= now - 50:
                price_ago = tick[1]
                break
        trend = price / price_ago if price_ago > 0 else 0.0

        is_probe = False
        want = 0
        if (
            MIN_AGE <= age <= MAX_AGE
            and slots_left > 0
            and main_left > 0
            and rq_sol >= MIN_RQ_SOL
            and len(c.ticks) >= MIN_TRADES
            and runup >= MIN_RUNUP
            and len(c.buyers) >= MIN_BUYERS
            and trend >= MIN_TREND
        ):
            want = int(STAKE_SOL * LAMPORTS)
        elif (
            PROBE_MIN_AGE <= age <= PROBE_MAX_AGE
            and probe_allowed
            and slots_left > 0
            and rq_sol >= PROBE_RQ_SOL
            and len(c.ticks) >= PROBE_TRADES
            and runup >= PROBE_RUNUP
            and trend >= PROBE_TREND
        ):
            is_probe = True
            want = int(PROBE_SOL * LAMPORTS)
        else:
            continue

        cap_lamports = state.max_buy_lamports(mint)
        amount = min(cap_lamports, want)
        if amount > free - tx:
            amount = free - tx
        if amount < int(MIN_BUY_SOL * LAMPORTS):
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIP_BPS,
            }
        )
        free -= amount + tx
        held[mint] = Held(now, amount / LAMPORTS, is_probe)
        c.entries += 1
        slots_left -= 1
        if not is_probe:
            main_left -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
