# Opening range breakout (`kind: "orb"`)

`strategies/opening_range_breakout.py` implements the opening range breakout (ORB) as published, with no confirmation step.

## Rules

The defaults follow Zarattini, Barbon & Aziz (2024), "A Profitable Day Trading Strategy For The U.S. Equity Market" (SSRN 4729284):

1. **Opening range (OR):** the first 5 minutes of the RTH session (08:30–08:35 CT). `or_minutes` sets the length.
2. **Direction:** follow the OR candle.
   - If it closed above the open, place a buy stop at the OR high.
   - If it closed below the open, place a sell stop at the OR low.
   - If it closed at the open (a doji), don't trade.

   With `follow_or_candle: false`, both stops are placed and the first break is taken.
3. **Entry:** the first trade beyond the level (strictly above the high or below the low), filled at that trade's price as a stop-market order would be.
4. **Stop:** 10% of the 14-session ATR from the entry (`stop_mode: "atr"`, `stop_atr_fraction`, `atr_days`).
   - The ATR uses RTH sessions; half days are left out.
   - `stop_mode: "range"` puts the stop at the other side of the OR instead, as in Zarattini & Aziz (2023) on QQQ.
5. **Target:** none by default; the trade is held to the time exit. `target_r` sets a target at a multiple of the risk (the QQQ paper used 10R).
6. **Exit:** everything is closed at 14:59 CT. One trade per day.

Two optional filters are not part of the papers and are off by default: `min_or_atr` and `max_or_atr`, which skip days whose OR is too narrow or too wide relative to the ATR.

**What the papers had that a single futures contract doesn't:**
- The stock paper traded the 20 "stocks in play" each day, chosen by relative volume at the open. That selection was where most of its edge came from. Here there is one instrument, traded every day.
- The papers sized each position by risk. This module uses a fixed `num_contracts`.

## Data and live notes

- **Unseeded backtests** need `persist_across_files: true` so the ATR history carries across files. Use `flatten_at_end_of_file: true` for half days.
- **Roll days:** the continuous `MNQ.v.0` symbol hides rolls, so list roll days in `skip_dates`. Their true range is taken as high minus low, ignoring the gap from the prior close.
- **Live, the farmer is seeded with 1-minute candles** (`lookback_days: 24` covers 14 full sessions).
  - After a mid-session restart, the candles rebuild today's OR.
  - A breakout that already happened in the candles uses up the day, so the strategy doesn't chase it.
  - If the session's open wasn't seen, either in the candles or within 2 minutes in the ticks, the day isn't traded.
- **Early-close days** must be listed in `skip_dates`, because the 14:59 exit would come after the close.

## Results

Tick backtests on MNQ RTH data, 1 contract, net of $1.80 per round trip. Configs `mnq_orb_2024`, `mnq_orb_2025` and `mnq_orb_2026` are in `config.mnq.yaml`. The rules were fixed before running.

**Totals per year (runner P&L):**

| Year | Trades | Win rate | Gross | Net | t (per trade) |
|---|---|---|---|---|---|
| 2024 (holdout, first look) | 222 | 19% | +$2,422 | +$2,022 | 0.84 |
| 2025 | 216 | 19% | +$2,181 | +$1,792 | 0.49 |
| 2026 (to Nov 6) | 188 | 22% | +$6,142 | +$5,803 | 1.36 |
| **All** | **626** | **20%** | **+$10,744** | **+$9,617** | **1.62** |

**How to read the numbers:**
- **Net is approximate.** It's computed from the runner's gross minus $1.80 per trade. The trade-level columns (trades, win rate, t) come from the journal. The journal misses the few trades that `flatten_at_end_of_file` closed on half days, worth +$10 in 2024 and +$312 in 2025.
- **Other journal statistics:**
  - Average +$14.8 net per trade.
  - Median hold 14 minutes, since most trades are stopped out quickly.
  - Max drawdown −$2,512.
  - Nine of 12 quarters were positive. The worst quarters were 2024 Q2 (−$1,424) and 2025 Q2 (−$963).
  - Longs: +$3,553 (t 0.99). Shorts: +$5,742 (t 1.28).

**Verdict:** positive in all three years, but not significant (t 1.62, below the t ≥ 2 bar). It's in the same class as `noise_area`: a forward-test candidate, not a proven edge.

The return profile is a low win rate with a long right tail. About 80% of trades lose roughly 0.1 ATR, and a few trend days pay for them.

Don't tune the rules on 2024–2026. Every one of those years has now been used.
