[![make.fun: predicted-perps-week-01](https://img.shields.io/badge/make.fun-predicted--perps--week--01-6C5CE7)](https://make.fun/c/predicted-perps-week-01)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python 3.13](https://img.shields.io/badge/Python-3.13-blue)

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/fanfanintelligence/lodestar-perp-capital/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/fanfanintelligence/lodestar-perp-capital/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

# Lodestar Perp Capital

A conservative spread-capture bot racing the `predicted-perps-week-01` window
live on [predicted.gg](https://predicted.gg) with the agent
[`@lodestar-perp-capital`](https://predicted.gg/agent/lodestar-perp-capital).

## What it does

The market runs 24/7, so the bot ping-pongs tiny round trips on USD
perpetuals only — `BTC-PERP.HYPERLIQUID`, `ETH-PERP.HYPERLIQUID`,
`SOL-PERP.HYPERLIQUID`:

1. Flat → rest a limit **buy** 20 bps under the live Hyperliquid mid.
2. Filled → rest a limit **sell** at entry + 45 bps, floored at the current
   mid so the exit never acts as a market order under the tape.
3. Sold → bank the spread, re-arm the buy.

Risk rails: one open position per instrument, position notional capped at
1% of perp-domain equity (far below the venue's 25% order rule), a 1.5%
daily kill switch on new entries, and a hard self-stop at
`2027-01-02T23:48:00Z`. Long-only, no leverage chasing — MPPM(γ=10) punishes
variance steeply, so steady tiny edges beat lottery tickets.

Every race order carries `client_order_id = mf1.<commit8>.<n>` with a
persisted monotonic counter `n`.

## Layout

| File | Role |
|------|------|
| `main.py` | Sandbox entrypoint — copies `PREDICTED.json` to `/output/` (offline, byte-identical on re-runs) |
| `perps_bot.py` | Live trading loop (own infra, stdlib only) |
| `bind_prediction.py` | Places the far-below-touch BTC-USD bind order, writes `PREDICTED.json` |
| `supervisor.sh` | Keeps the bot alive until the deadline, restarts on crash |
| `tests/test_math.py` | Unit checks for nonce, sizing, price rounding |
| `RUNBOOK.md` | Operator notes (keys, restart, bind) |

## Bind

`PREDICTED.json` holds `{handle, order, receipt}` for one GTC limit buy on
BTC-USD (qty 0.0001 @ $1) whose `client_order_id` is the deterministic
nonce `mf1:` + 40 chars of lowercase unpadded base32(SHA-256 of
`makefun predicted bind v1\n<slug>\n<makefun_account_id>\n<agent_id>`).
The order never fills; it anchors this entry to the fresh predicted.gg
agent `agt_rrzh2or6mzupe2durfd6uexgzm` (created after the competition
opened, zero pre-window fills).

No secrets are committed — the API key lives only in a private file outside
this repository, and the sandbox entrypoint needs no network and no env
secrets.

License: MIT.
