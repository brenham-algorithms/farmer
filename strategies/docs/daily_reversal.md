# Daily reversal (`kind: "daily_reversal"`)

`strategies/daily_reversal.py` runs two published short-term mean-reversion rules for equity index futures. It decides once a day and holds positions for days.

## Rules

| `rule` | Source | Entry, at the close | Exit |
|---|---|---|---|
| `ibs` | Pagonidis (2014) | IBS = (close − low) / (high − low). Long below 0.2; short above 0.8 if `long_short`. | Re-decided at every close: stay in while the same signal repeats, otherwise exit, or reverse on the opposite signal. |
| `rsi2` | Connors & Alvarez (2008) | Long when close > SMA(200) and RSI(2) < 10. Short (if `long_short`) when close < SMA(200) and RSI(2) > 90. | Close above SMA(5) for a long, or below it for a short. |

**For both rules:**
- **Fills:** at the first trade after the decision.
- **Protective stop:** 3 × ATR(20) from the entry, checked on every tick. A stop that gaps is filled at the trade price.
- **Stop-out days:** a day with a stop makes no decision at its close.

## Bars

- **UTC days.** Bars run from 00:00 to 24:00 UTC, which is 18:00/19:00 CT, about an hour into the evening session. That matches the Databento `ohlcv-1d` bars the research used. These are not cash-session bars.
- **Weekend dates are left out.** So are thin days: a day with volume below 0.2 × the median of the last 20 bars from the same source, which in practice is a holiday.
- **Fill timing.** A decision is filled at the first trade of the next weekday UTC date. A Friday decision fills at Monday 00:00 UTC, not at the Sunday open.
- **One difference from the research:** before a mid-week holiday, live fills at the holiday's first trade, while the research filled the day after.

## History, rolls and restarts

- **History file.** The 200-day average needs more history than the seed candles cover. Completed bars are saved to `history_file`, the last `max_history_bars`.
- **Starting the file.** Create it once from the research data:

  ```bash
  python seed_daily_history.py --csv daily_historical/ES.ohlcv-1d.csv --root ES \
      --out data/state/mes_daily_ibs.json data/state/mes_daily_rsi2.json
  ```

  MES and ES trade at the same price.
- **Seeding on start.** 1-hour candles (`aggregation_params`, `candle_length: 60`) fill in the days since the file ends.
  - The first seed day is partial, so it's dropped.
  - The last seed day is the bar in progress.
  - The seed window must overlap the file's last day.
- **Rolls.** On a contract change, the stored bars are shifted by the close difference on the latest day both sources have, which back-adjusts them onto the new contract. If no day overlaps, the stored history is dropped and a warning is logged.
- **Restarts.** The farmer flattens on shutdown. With `resume_on_start`, the rules are replayed over the history on start, and the position they currently hold is re-entered at the first weekday trade, with the stop it had. If price is already beyond that stop, it isn't re-entered.
  - Each restart costs one round trip.
  - Entries are at the current price, not the original one.
- **Without a history file**, `ibs` can trade after about 20 bars. `rsi2` can't trade until it has 200 bars.

## Research and validation

**Research:** pre-registered tests on back-adjusted daily bars, 2010-06 to 2026-11, 1 micro, $1.80 per round trip plus rolls.

The fairer measure is the t-stat of each trade's percentage return minus buy-and-hold drift for the same days:

| ES, long/short | 2010–17 | 2018–26 | Net on 1 MES | Max drawdown |
|---|---|---|---|---|
| IBS | 2.22 | 2.15 | +$16.8k (1,476 trades) | −$4.5k |
| RSI(2) | 2.52 | 1.26 | +$11.5k (168 trades) | −$2.3k |

On other markets:
- **NQ:** IBS long/short had a t of 0.69 then 2.66. RSI(2) failed after 2018.
- **YM and RTY:** same direction, t about 1.
- **NQ alongside ES IBS:** the daily P&L correlation is +0.78, so it's the same trade and adds nothing.

**Validation:** the research ES bars were replayed as ticks through `daily_reversal_handler`.
- All four variants (IBS and RSI(2), each long-only and long/short) took the same 2,355 entries as the research, on the same days and in the same directions.
- RSI(2) gross P&L matched to the dollar.
- IBS was $266 short, which is the open profit on the position still held at the end.

All years are used. Judge the rules on forward data only, and don't tune them.
