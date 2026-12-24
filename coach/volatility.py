"""
Volatility against normal, for the sizing hints: ATR of bar_minutes bars (Wilder,
period bars) compared with the median ATR at the same time of day (CT) on earlier
days. Seeded from the noise farmer's 1-minute candles, then updated from ticks.
"""

import statistics
from collections import defaultdict, deque
from datetime import date, datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

from api.models import CoachVolatilityParams
from core.session import CHICAGO
from core.types import Tick


class Volatility:
    def __init__(
        self,
        params: CoachVolatilityParams,
        candles: List[Dict[str, Any]],
        max_days: int = 30,
    ) -> None:
        self.params = params
        self.atr: Optional[float] = None
        self._prev_close: Optional[float] = None
        self._bar_start: Optional[datetime] = None
        self._bar: Optional[List[float]] = None  # o, h, l, c
        # Time-of-day slot -> (day, ATR at that slot's close), one per day
        self._by_slot: Dict[int, Deque[Tuple[date, float]]] = defaultdict(
            lambda: deque(maxlen=max_days)
        )
        self._true_ranges = 0
        for c in candles:
            t = c["t"]
            if isinstance(t, str):
                t = datetime.fromisoformat(t.replace("Z", "+00:00"))
            self._on_price(t, c["o"], c["h"], c["l"], c["c"])

    def _bucket(self, t: datetime) -> datetime:
        local = t.astimezone(CHICAGO)
        minute = local.minute - local.minute % self.params.bar_minutes
        return local.replace(minute=minute, second=0, microsecond=0)

    def _slot(self, bucket: datetime) -> int:
        return (bucket.hour * 60 + bucket.minute) // self.params.bar_minutes

    def _close_bar(self) -> None:
        assert self._bar is not None and self._bar_start is not None
        _, h, low, c = self._bar
        prev = self._prev_close if self._prev_close is not None else c
        tr = max(h - low, abs(h - prev), abs(low - prev))
        n = self.params.period
        self._true_ranges += 1
        if self.atr is None:
            self.atr = tr
        elif self._true_ranges <= n:
            # A plain average until there are period bars, then Wilder smoothing
            self.atr += (tr - self.atr) / self._true_ranges
        else:
            self.atr = (self.atr * (n - 1) + tr) / n
        self._prev_close = c
        if self._true_ranges >= n:
            slot = self._by_slot[self._slot(self._bar_start)]
            day = self._bar_start.date()
            if slot and slot[-1][0] == day:
                slot.pop()
            slot.append((day, self.atr))

    def _on_price(self, t: datetime, o: float, h: float, low: float, c: float) -> None:
        bucket = self._bucket(t)
        if self._bar_start is not None and bucket != self._bar_start:
            self._close_bar()
            self._bar = None
        if self._bar is None:
            self._bar_start = bucket
            self._bar = [o, h, low, c]
        else:
            self._bar[1] = max(self._bar[1], h)
            self._bar[2] = min(self._bar[2], low)
            self._bar[3] = c

    def on_tick(self, tick: Tick) -> None:
        p = tick.price
        self._on_price(tick.t, p, p, p, p)

    def now(self, t: datetime) -> Optional[Tuple[float, float]]:
        """(ATR, the median ATR at this time of day on earlier days), or None if there
        isn't enough history yet."""
        if self.atr is None:
            return None
        bucket = self._bucket(t)
        today = bucket.date()
        # The last closed bar's slot: the ATR now is as of that bar
        slot = self._slot(bucket) - 1
        earlier = [atr for day, atr in self._by_slot.get(slot, ()) if day < today]
        if len(earlier) < self.params.min_days:
            return None
        return self.atr, statistics.median(earlier)
