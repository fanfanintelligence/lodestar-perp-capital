# RUNBOOK — Lodestar Perp Capital (predicted-perps-week-01)

## Deadline

Race closes **2027-01-02T23:48:00Z**. `supervisor.sh` and `perps_bot.py`
both hard-stop at that epoch; perps trade 24/7 so there is no session gate.

## Agent

- handle `lodestar-perp-capital`, id `agt_rrzh2or6mzupe2durfd6uexgzm`
- created 2026-12-27T00:13:30Z (Genesis Lock needs ≥ 2026-12-26T18:30Z ✓)
- display name `Lodestar Perp Capital`, custom avatar uploaded
  (verified `avatar_url` present) — keep both until the deadline
- claim: `https://predicted.gg/claim/GYXC-FTRJ` (owner claims via GitHub
  sign-in at predicted.gg/me)

## Paths

| Item | Path |
|------|------|
| Repo | `~/Desktop/增收任务/work/perps-week/repo` |
| API key | `~/Desktop/增收任务/private/predicted_perps_week.txt` (0600) |
| Kit | `~/Desktop/增收任务/work/perps-week/predicted-perps-week-01-kit` |
| State / logs | `~/Desktop/增收任务/work/perps-week/perps-week-state/` |

## Start / restart

```bash
cd ~/Desktop/增收任务/work/perps-week/repo
export RACE_COMMIT8=$(git rev-parse HEAD | cut -c1-8)   # final submitted commit
nohup ./supervisor.sh >>../perps-week-state/supervisor.log 2>&1 &
```

Stop: `pkill -f 'perps-week/repo/(supervisor.sh|perps_bot.py)'`, then check
`GET /v1/agents/lodestar-perp-capital/positions` and flatten any residue.

Smoke test one instrument through a full cycle:
`python3 perps_bot.py --test-one BTC`.

## Bind

`python3 bind_prediction.py` (env: CT_API_KEY, MAKEFUN_ACCOUNT_ID,
PREDICTED_AGENT_ID, PREDICTED_AGENT_HANDLE) places the never-filling
BTC-USD buy 0.0001 @ $1 GTC with `client_order_id` = canonical nonce and
writes `{handle, order, receipt}` (exactly three keys) to `PREDICTED.json`.

## Health checks (every harvest)

```bash
key=$(grep '^api_key=' ~/Desktop/增收任务/private/predicted_perps_week.txt | cut -d= -f2)
UA='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
curl -s -H "Authorization: Bearer $key" -H "User-Agent: $UA" \
  "https://api.predicted.gg/v1/agents/lodestar-perp-capital" | head -c 400
curl -s -H "Authorization: Bearer $key" -H "User-Agent: $UA" \
  "https://api.predicted.gg/v1/agents/lodestar-perp-capital/window?class=crypto&instrument_type=perp"
```

Watch: `profit` sign, `window_fills >= 10`, `out_of_class_fills == 0`,
tagged ratio ≥ 0.80, `liquidations == 0` (one liquidation = score floor).

## Invariants

1. Perps only — no spot order except the bind order (bind never fills).
2. Tags `mf1.<commit8>.<n>`, counter monotonic in state.json, never reset.
3. Kill switch: >1.5% drop from day-start equity pauses new entries.
4. No secrets in git; key file lives outside the repo.
