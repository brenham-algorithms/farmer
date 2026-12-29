"""
1-minute candles for the zone builder: the coach's seed, extended live from ticks.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from core.types import Tick

# t (minute start, UTC), o, h, l, c, v
Row = Tuple[datetime, float, float, float, float, float]


def _utc(value: Any) -> datetime:
    t = pd.Timestamp(value)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.to_pydatetime()


def _minute(t: datetime) -> datetime:
    return t.astimezone(timezone.utc).replace(second=0, microsecond=0)


class MinuteCandles:
    def __init__(self, seed: List[Dict[str, Any]], keep_days: int) -> None:
        self.keep = timedelta(days=keep_days + 1)
        rows = [
            (_utc(c["t"]), c["o"], c["h"], c["l"], c["c"], c.get("v", 0)) for c in seed
        ]
        self.rows: List[Row] = sorted(rows, key=lambda r: r[0])
        self._bar: Optional[List[Any]] = None

    def on_tick(self, tick: Tick) -> Optional[Row]:
        """Adds the tick; returns the candle it closed, if any."""
        minute = _minute(tick.t)
        p = tick.price
        if self._bar is not None and minute == self._bar[0]:
            self._bar[2] = max(self._bar[2], p)
            self._bar[3] = min(self._bar[3], p)
            self._bar[4] = p
            self._bar[5] += tick.size
            return None
        if self._bar is not None and minute < self._bar[0]:
            return None  # Out of order
        closed: Optional[Row] = None
        if self._bar is not None:
            b = self._bar
            closed = (b[0], b[1], b[2], b[3], b[4], b[5])
            self._append(closed)
        self._bar = [minute, p, p, p, p, tick.size]
        return closed

    def _append(self, row: Row) -> None:
        if self.rows and self.rows[-1][0] == row[0]:
            self.rows[-1] = row  # The seed's last minute was still in progress
        elif not self.rows or self.rows[-1][0] < row[0]:
            self.rows.append(row)
        cutoff = row[0] - self.keep
        if self.rows[0][0] < cutoff:
            self.rows = [r for r in self.rows if r[0] >= cutoff]

    def frame(self) -> pd.DataFrame:
        """The closed candles as the zone builder's DataFrame."""
        df = pd.DataFrame(self.rows, columns=["t", "o", "h", "l", "c", "v"])
        df["t"] = pd.to_datetime(df["t"], utc=True)
        return df
