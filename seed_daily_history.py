"""
Write a daily_reversal history file from Databento daily bars (download_databento_daily.py).

The strategy needs more daily bars than the seed candles provide (RSI(2) uses a 200-day
trend average), so its history file is started from the research data once. The bars are
the front contract (ROOT.v.0), back-adjusted across rolls with ROOT.v.1, with weekend and
thin days (holidays) left out, as in the research. On its first start the farmer shifts
them onto its own contract using a day both have, so the file must reach within the seed
window (aggregation_params.lookback_days) of the start date.

MES and ES (MNQ and NQ) trade at the same price, so the ES file seeds an MES farmer.

Example:
    python seed_daily_history.py --csv daily_historical/ES.ohlcv-1d.csv --root ES \\
        --out data/state/mes_daily_ibs.json data/state/mes_daily_rsi2.json
"""

import argparse
import json
import os

import pandas as pd

from strategies.daily_reversal import DailyBar


def load(csv: str, root: str, min_volume_ratio: float, lookback: int) -> pd.DataFrame:
    df = pd.read_csv(csv)
    df["d"] = pd.to_datetime(df.ts_event).dt.tz_localize(None)
    v0 = df[df.symbol == f"{root}.v.0"].set_index("d").sort_index()
    v1 = df[df.symbol == f"{root}.v.1"].set_index("d").sort_index()
    v1 = v1[~v1.index.duplicated()].reindex(v0.index)
    if v0.empty:
        raise SystemExit(f"No {root}.v.0 rows in {csv}")

    # Back-adjust: on a roll day the gap is the prior day's v.1 close minus its v.0 close
    roll = v0.instrument_id.ne(v0.instrument_id.shift())
    roll.iloc[0] = False
    gap = (v1.close.shift() - v0.close.shift()).where(roll, 0.0).fillna(0.0)
    offset = gap[::-1].cumsum()[::-1].shift(-1).fillna(0.0)
    out = v0[["open", "high", "low", "close"]].add(offset, axis=0)
    out["volume"] = v0.volume

    median = v0.volume.rolling(lookback, min_periods=5).median()
    keep = (v0.volume > median * min_volume_ratio) & (
        pd.DatetimeIndex(v0.index).day_of_week < 5
    )
    return out[keep]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--csv", required=True, help="Databento ohlcv-1d CSV")
    parser.add_argument(
        "--root", required=True, help="e.g. ES (uses ES.v.0 and ES.v.1)"
    )
    parser.add_argument(
        "--out", nargs="+", required=True, help="History file(s) to write"
    )
    parser.add_argument(
        "--bars", type=int, default=400, help="Most recent bars to keep"
    )
    parser.add_argument("--min-volume-ratio", type=float, default=0.2)
    parser.add_argument("--volume-lookback", type=int, default=20)
    parser.add_argument("--force", action="store_true", help="Overwrite existing files")
    args = parser.parse_args()

    df = load(args.csv, args.root, args.min_volume_ratio, args.volume_lookback)
    df = df.tail(args.bars)
    columns = [df[c].tolist() for c in ("open", "high", "low", "close", "volume")]
    bars = [
        DailyBar(
            day=d.date(),
            open=o,
            high=h,
            low=low,
            close=c,
            volume=v,
            source=f"databento:{args.root}",
        ).to_json()
        for d, o, h, low, c, v in zip(pd.DatetimeIndex(df.index), *columns)
    ]
    for path in args.out:
        if os.path.exists(path) and not args.force:
            raise SystemExit(f"{path} exists; pass --force to overwrite it")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            json.dump({"bars": bars}, f)
        print(
            f"Wrote {len(bars)} bars ({bars[0]['day']} to {bars[-1]['day']}) to {path}"
        )


if __name__ == "__main__":
    main()
