# Confirmed-Runner Momentum Scalper

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Amusu781/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Amusu781/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the make.fun bounty
[Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8).
It trades pump.fun bonding curves in the `pumpfun-replay/v2` harness
(`pumpfun-forward-6h` template), ranked by net PnL. Paper money only —
10 SOL starting cash, no real funds.

## Strategy

A momentum scalper on **confirmed runners**, not launch sniping — the pattern
that won the two similar completed sprints this was modelled on.

- **Seasoned entries.** A coin is watched from its `CreateEvent`, but may only
  be bought once it has proved itself: enough slots since creation, real SOL
  reserves inside a healthy band (real money has arrived; not a fresh launch
  or a nearly-complete curve), price up over the entry window without running
  away, sitting near its window high, with net SOL flowing in and the inflow
  accelerating (newer half beats older half), spread across several distinct
  buyers so no single wallet dominates the move.
- **Small first buy, pyramid into strength.** The first buy is a probe. A
  tranche is added only while the price is above the last buy's decision
  price, the position is in profit and net flow is still positive, up to a
  fixed total stake per coin.
- **Fast exits.** Every position carries a hard stop loss, a take-profit and a
  trailing stop (armed once the position is up), plus a maximum hold, a fade
  exit when net flow turns negative, and an immediate exit on a large single
  sell.
- **Breadth and drawdown control.** Small equal stakes across many mints,
  capped by `max_open_positions` and `max_orders_per_batch`, so no single
  coin decides the result. The replay closes a position when its curve
  completes and flattens the rest at the end.

Fully deterministic: a pure function of the batches the harness sends — no
clock, no environment reads, no randomness, no I/O. The entry is executed
twice by the grader and the two action logs must match byte for byte.

## Run it

```bash
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks `agent-fun/replay/v2` on stdin/stdout via the vendored shim
in `vendor/makefun_bot.py` (kept out of authorship counts). It reads one JSON
line per batch, replies with exactly one line of orders per batch, and prints
diagnostics to stderr only.

## Files

- `main.py` — the bot (strategy + harness wiring)
- `vendor/makefun_bot.py` — the kit's Python SDK shim, vendored byte for byte
- `LICENSE` — MIT

Built with [make.fun](https://make.fun) — referral code `8a2dzbnc`.
