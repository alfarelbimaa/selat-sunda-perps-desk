# Selat Sunda Perps Desk

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/alfarelbimaa/selat-sunda-perps-desk/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/alfarelbimaa/selat-sunda-perps-desk/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Entry for the make.fun bounty
[predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01):
a live crypto perpetuals bot on [predicted.gg](https://predicted.gg/a/selat-sunda-perps-desk),
scored by MPPM (gamma = 10) over eight UTC calendar-day splits.

## Strategy

- **Universe**: BTC / ETH / SOL / XRP / HYPE perpetuals
  (`<BASE>-PERP.HYPERLIQUID`, `asset_class: "crypto"`), base weights
  30 / 25 / 20 / 15 / 10. Perpetuals only — no spot orders in the race.
- **Signal**: blended momentum per asset (1h + 4h candle returns and the
  24h mark move, Hyperliquid public API), deadband for weak signals, and
  a mean-reversion trim when a sharp 15-minute counter-move fights the
  4h trend. Long or short, whichever the tape says.
- **Sizing**: gross exposure scales with signal strength, capped near
  1.2x equity (0.45x per asset), orders chunked at $250 — far under the
  25%-of-equity single-order cap. Adverse funding above 0.01%/h cuts an
  asset's target by 30%.
- **UTC-day risk rails** (gamma = 10 punishes big daily swings): profit
  lock at +$300, trailing lock armed at +$180 keeping 60% of the peak,
  targets halved at -$180, hard stop at -$300. A lock or stop flattens
  the book and halts re-entry until the next UTC day. The book is
  flattened 20 minutes before the deadline; leverage stays far from
  any liquidation.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13, stdlib only): copies
  `PREDICTED.json` from `/bot` to `/output/PREDICTED.json`, byte-identical.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the fresh
  predicted.gg agent `selat-sunda-perps-desk`.
- `python/main.py` — the live trading bot (runs on the entrant's own
  machine; `CT_API_KEY` and `RACE_COMMIT8` from the environment, every
  race order tagged `mf1.<commit8>.<n>`).
- `python/bind.py` — helper that placed the resting bind order and
  wrote `PREDICTED.json`.

## License

MIT — see [LICENSE](LICENSE).
