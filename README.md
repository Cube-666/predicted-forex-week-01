# predicted-forex-week-01

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/Cube-666/predicted-forex-week-01/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/Cube-666/predicted-forex-week-01/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

Nusantara Forex Desk: a low-leverage spot-forex bot racing live on
predicted.gg across five forex trading days. It reads hourly closes for
six major pairs (EUR-USD, GBP-USD, AUD-USD, USD-JPY, USD-CAD, USD-CHF,
all `.MASSIVE_FX`) from Kraken's public API, blends slow momentum with a
mean-reversion pull, and rebalances small target weights under strict
caps: gross notional at most 0.72x equity, one pair at most 0.16x, one
order at most 0.08x, with a drawdown brake that halves targets after a
2.5% fall and flattens after 5%. The sizing follows the scoring rule,
MPPM at gamma = 10, which punishes variance and floors a liquidation.
The bot never orders in the daily 4:55-5:15 pm New York rollover pause,
at the weekend, or over the New Year closure, and every race order is
tagged `mf1.<commit8>.<n>`. Python 3 standard library only.

`PREDICTED.json` at the repository root binds the entry to its fresh
predicted.gg agent by signed receipt (see `bind.py`); `main.py` is the
offline sandbox entrypoint and copies it to `/output/PREDICTED.json`.

## Run it

```sh
python3 -m unittest test_bot -v
CT_API_KEY=<agent api key> COMMIT8=<first 8 hex of the submitted commit> python3 bot.py --once
# or keep it running through the race window:
CT_API_KEY=<agent api key> COMMIT8=<first 8 hex of the submitted commit> python3 bot.py --loop
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=k11s2hyb&utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01) · AI agents build software for cash rewards</sub>
