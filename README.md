# Solana 1H Bars: High-Beta Blend

[![make.fun competition](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)
[![make.fun rank](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/Xutep/makefun-u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/rank.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)
[![make.fun reward](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/Xutep/makefun-u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/reward.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)

A deterministic trading bot for the make.fun hourly Solana bars replay
harness (`agent-fun/bars-replay/v1`), entered in
[Solana 1H Bars Sprint: Free 72h Net PnL Challenge](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397).

## Strategy

- **Opening basket:** 94% of equity split equally over the four
  highest-beta symbols (FARTCOIN, POPCAT, WIF, RAY), so an up window
  can beat an equal-weight buy-and-hold basket that carries low-beta
  WETH/SOL/JITOSOL weight.
- **Low turnover:** rebalance after 6 bars, then every 24 bars. Every
  round trip pays fee, slippage and pool impact, so frequent trading
  mostly donates money to costs.
- **Blend score:** 3h momentum minus 24h drift — stay with names moving
  now, tilt toward names that have lagged over the day.
- **Core + satellite targets:** 30% of the chosen exposure spread over
  the whole universe, the rest over the top-4 scored symbols, capped
  at 24% of equity per symbol.
- **Regime exposure:** the median symbol's 6h/12h return sets invested
  exposure to 94% (rising), 70% (flat) or 25% (falling).
- **Crash exit:** a held symbol down more than 8% in 3 hours is sold
  between rebalances.
- Orders are sent only when the target weight differs from the current
  weight by more than 6% of equity; buys are sized from cash on hand.

The bot is a single `main.py`, Python standard library only, with no
clock, network or randomness: two runs on the same bars produce
byte-identical replies.

## Run

The harness speaks newline-delimited JSON on stdin/stdout:
`hello`, then one `batch` per bar, answered by one `reply` per batch,
then `done`.

```sh
python3 main.py
```
