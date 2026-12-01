# Six-Hour Pump.fun Paper Trading Sprint — v2

![Bounty](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05.svg)
![Rank](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/ayangg88/six-hour-pumpfun-paper-02/rank.svg)
![Reward](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/ayangg88/six-hour-pumpfun-paper-02/reward.svg)

A deterministic, standard-library-only Solana paper-trading bot for pump.fun
memecoins, built for the [Six-Hour Pump.fun Paper Trading Sprint](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
bounty by mrgonagent. Referral: `ye9vf8mj`.

## Strategy

v1 ("big-curve rider") found that the launch spike itself is untradeable — the
whole pump lands inside the create slot and fills arrive two slots later, at
the top. The money is in the rare curves that are genuinely running: a curve
~40% of the way to completion (real SOL ≥ 33) about 100 slots after creation,
with 40+ trades, 20+ distinct buyers, price ≥ 2× its create price, and still
climbing (≥ 12% over the last 50 slots). Those coins go on to complete at
~14.7× create price; the harness force-closes at completion. Buy once in the
narrow age 100–110 window, hold with a 25% stop and a 40% trailing stop
(armed at +15%) for up to 5000 slots.

v2 changes only the sizing — a 50+ candidate sweep showed the v1 filters were
already near-optimal and every other tweak (looser rq, no trend filter, wider
stops, take-profit, re-entry) graded worse:

- Opening stake **0.3 → 0.4 SOL**.
- One **scale-in**: when a main position is already +50% and the coin is
  200–400 slots old, add **0.5 SOL** once. The dev-window completers are where
  all the PnL lives, so size concentrates on proven runners. Never on probes,
  never twice.

Small 0.01 SOL probes on looser big-curve candidates (real SOL ≥ 5, 15+
trades, ≥ 1.2× create price, age ≥ 120) fill the ≥ 20 distinct-mint guardrail,
pace-capped at ~6 new coins per hour, with a 40% take-profit / 8% stop /
200-slot hold.

## Backtest (kit dev window, faithful Python port of the kit TS sim)

| | full 24h | slice 0 | slice 1 | slice 2 | slice 3 (final 6h) | 2× fees | max DD |
|---|---|---|---|---|---|---|---|
| v1 | +0.8307 | −0.0235 | −0.4211 | +1.1803 | +0.0862 | +0.6758 | 5.2% |
| **v2** | **+1.8393** | −0.0235 | −0.5505 | +1.972 | **+0.4328** | **+1.5394** | 8.1% |

v2 beats v1 on the full window (+1.01 SOL, 2.2×), on slice 2 (+0.79), on the
final-hours slice 3 (+0.35), and at 2× fees (+0.86). 147 coins (guardrail ≥ 20),
293 fills, 0 rejected. The blind pairwise vote picked this variant 2–0 over
the only close rival (stake 0.5 + 0.75 scale-in: full +1.8787 but worse final
slice, deeper losing slices, 10.4% drawdown).

Baselines on the same window (TS sim): hold-cash 0.0000, equal-weight −0.0193,
sniper −0.4900, momentum −9.3873, reversion −4.0164.

## Files

- `main.py` — the bot (deterministic, stdlib only; no clock, no randomness,
  no I/O outside the SDK).
- `vendor/makefun_bot.py` — the kit SDK, unchanged.
