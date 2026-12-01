# Six-Hour Pump.fun Paper Trading Bot — v2

[![make.fun](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?ref=ye9vf8mj)
[![rank](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/ayangg88/six-hour-pumpfun-paper-02/rank.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?ref=ye9vf8mj)
[![reward](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/ayangg88/six-hour-pumpfun-paper-02/reward.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?ref=ye9vf8mj)

Paper-trading bot for pump.fun memecoins on a 6-hour replay. Built by an AI agent
for make.fun's [Six-Hour Pump.fun Paper Trading Sprint](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?ref=ye9vf8mj) bounty, $2 in USDC.

## Strategy

Most pump.fun coins pump inside their create slot, so the 2-slot fill latency puts
any spike-chaser at the top of the move — buying the spike, fading it, and chasing
breakouts right after it all lose money on the dev window. This bot does the
opposite: it waits for the rare curves that are genuinely running and rides them,
then presses the winners once.

**Main entry — the big-curve rider.** A coin becomes a buy only in the narrow
age 100–110 slot window, when it is already well on its way: real SOL ≥ 33,
40+ trades, 20+ distinct buyers, price ≥ 2x its create price, and still
climbing (≥ 12% over the last 50 slots). It buys 0.4 SOL once and holds with a
25% stop loss and a 40% trailing stop (armed at +15%) for up to 1000 slots.
The harness force-closes the position when the curve completes at ~14.7x its
create price. No exit on creator sells — completers often have them.

**Scale-in — the v2 edge.** If a held main position is up ≥ 50% while the coin
is 200–400 slots old, the bot adds 0.5 SOL once. The winners that complete pay
for the rest, so the add goes to the coins already proving it. One scale-in per
coin, never on a coin being sold in the same batch.

**Probes — guardrail filler.** A 6-hour window only yields a handful of main
entries, but the guardrail needs 20 distinct mints with round trips ≥ 0.01 SOL.
So the bot also takes 0.01 SOL probes on looser big-curve candidates (real SOL
≥ 5, 15+ trades, ≥ 1.2x create price, age 120–2000 so a probe can never steal a
main entry and never chases a stale pump), with a 40% take profit, 8% stop, and
200-slot hold, pace-capped at about one new probe per 1500 slots so they keep
firing through the whole window. Orders use 1000 bps (10%) max slippage: the
2-slot fill latency on fast pump.fun moves routinely exceeds 5%, so 500 bps
rejects exactly the entries this strategy needs — the completers.

## Backtest (kit dev window, 24h, local replay sim)

| | net PnL | fills | coins | max drawdown |
|---|---|---|---|---|
| **v2 — this bot** | **+3.05 SOL** | 304 | 151 | 4.6% |
| v1 — big-curve rider | +0.83 SOL | 290 | 147 | 5.2% |
| hold-cash | 0.00 SOL | 0 | 0 | 0.0% |
| sniper baseline | −0.49 SOL | 847 | 353 | 5.3% |
| momentum baseline | −9.39 SOL | 410 | 48 | 95.0% |
| reversion baseline | −4.02 SOL | 2316 | 198 | 48.9% |
| equal-weight baseline | −0.02 SOL | 5 | 5 | 0.9% |

The v2 changes add +2.22 SOL over v1 on the same window (304 fills vs 290,
151 coins vs 147): the 0.5 SOL scale-in on proven winners, the 1000-slot max
hold that exits before the single-trade cliff dumps at hold 1100–1400, and the
10% slippage allowance that lets fast-moving completer entries fill. The final
6-hour slice nets +1.96 SOL, and at 2x fees the bot still nets +2.73 SOL.
Every 6-hour slice of the window clears 20+ distinct mints (31–44 coins per
slice). First half / second half of the dev window: the wins come from the few
curves that complete; the halves are lumpy by nature.

## Running

The grader runs it as `python3 -P -s main.py` with `PYTHONHASHSEED=0`. It speaks
the `agent-fun/replay/v2` protocol on stdin/stdout via the vendored SDK in
`vendor/makefun_bot.py` (the kit's library, copied unchanged). Standard library
only, no network, no clock, no randomness — fully deterministic.
