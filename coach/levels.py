"""
Moving levels, RTH only. Untested: the alerts say so, and they default to notify.
  - VWAP bands: price at the RTH VWAP +/- N standard deviations, a fade back toward
    VWAP. Re-armed once price is back inside 1 standard deviation.
  - 200 EMA pullback: in a trend (every 1-minute close for ema_trend_minutes on one
    side of the EMA, and the EMA higher, or lower, than ema_slope_minutes ago), price
    back to the EMA is a bounce in the trend's direction. Re-armed once price is
    rearm_points away.
"""

from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

from api.models import CoachLevelParams
from calculations.ema import LiveEma
from calculations.vwap import LiveVwap
from core.session import CHICAGO
from core.types import Tick

from .alerts import Alert
from .zones import RTH_CLOSE, RTH_OPEN


def _minutes_since_open(t: datetime) -> Optional[float]:
    local = t.astimezone(CHICAGO)
    if not RTH_OPEN <= local.time() < RTH_CLOSE:
        return None
    opened = local.replace(
        hour=RTH_OPEN.hour, minute=RTH_OPEN.minute, second=0, microsecond=0
    )
    return (local - opened).total_seconds() / 60


class MovingLevels:
    def __init__(
        self,
        params: CoachLevelParams,
        candles: List[Dict[str, Any]],
        label: str = "MNQ",
    ) -> None:
        self.params = params
        self.label = label
        self.vwap = LiveVwap(
            session_reset_hour=RTH_OPEN.hour, session_reset_minute=RTH_OPEN.minute
        )
        self.vwap.seed_from_candles(candles)
        self.ema: Optional[LiveEma] = (
            LiveEma(params.ema_period, 1, candles) if candles else None
        )
        self._closes: Deque[Tuple[float, float]] = deque(  # (close, ema) per minute
            maxlen=max(params.ema_trend_minutes, params.ema_slope_minutes) + 1
        )
        self._minute: Optional[datetime] = None
        self._last: Optional[float] = None
        self._vwap_armed: Dict[Tuple[float, str], bool] = {}
        self._ema_armed = True
        self._trend: Optional[str] = None  # up or down, as of the last close

    def on_tick(self, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        self.vwap.on_tick(tick)
        if self.ema is None:
            self.ema = LiveEma(self.params.ema_period, 1, [{"c": tick.price}])
        # The EMA takes the closed minute first, so the close is judged against it
        self.ema.on_tick(tick)
        minute = tick.t.replace(second=0, microsecond=0)
        if self._minute is not None and minute != self._minute and self._last:
            self._on_close(self._last)
        self._minute, self._last = minute, tick.price

        since_open = _minutes_since_open(tick.t)
        if since_open is None:
            self._vwap_armed.clear()
            return alerts
        if since_open >= self.params.vwap_min_minutes:
            alerts += self._vwap(tick)
        alerts += self._ema(tick)
        return alerts

    def _on_close(self, close: float) -> None:
        assert self.ema is not None
        self._closes.append((close, self.ema.value))
        p = self.params
        if len(self._closes) <= max(p.ema_trend_minutes, p.ema_slope_minutes):
            self._trend = None
            return
        recent = list(self._closes)[-p.ema_trend_minutes :]
        ema_now = self._closes[-1][1]
        ema_then = self._closes[-1 - p.ema_slope_minutes][1]
        if all(c > e for c, e in recent) and ema_now > ema_then:
            self._trend = "up"
        elif all(c < e for c, e in recent) and ema_now < ema_then:
            self._trend = "down"
        else:
            self._trend = None

    def _alert(self, kind: str, tick: Tick, text: str, speech: str, **data) -> Alert:
        return Alert(
            type=f"level.{kind}",
            t=tick.t,
            text=text,
            speech=speech,
            symbol=tick.symbol,
            data={"price": tick.price, "untested": True, **data},
        )

    def _vwap(self, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        vwap, sd = self.vwap.vwap, self.vwap.std_dev
        if sd <= 0:
            return alerts
        z = (tick.price - vwap) / sd
        if abs(z) < 1:
            self._vwap_armed.clear()
        for n in self.params.vwap_bands:
            side = "upper" if z > 0 else "lower"
            if abs(z) < n or not self._vwap_armed.get((n, side), True):
                continue
            self._vwap_armed[(n, side)] = False
            sign = "+" if z > 0 else "-"
            band = vwap + n * sd if z > 0 else vwap - n * sd
            fade = "short" if z > 0 else "long"
            alerts.append(
                self._alert(
                    "vwap_band",
                    tick,
                    f"{self.label} at VWAP {sign}{n:g} sigma ({band:.2f}): a {fade} fade "
                    f"back toward VWAP {vwap:.2f}. Untested.",
                    f"At VWAP {sign}{n:g} sigma.",
                    vwap=round(vwap, 2),
                    band=round(band, 2),
                    sigma=n if z > 0 else -n,
                )
            )
        return alerts

    def _ema(self, tick: Tick) -> List[Alert]:
        assert self.ema is not None
        ema, price = self.ema.value, tick.price
        if abs(price - ema) >= self.params.rearm_points:
            self._ema_armed = True
        if self._trend is None or not self._ema_armed:
            return []
        touched = (
            price <= ema + self.params.ema_touch_points
            if self._trend == "up"
            else price >= ema - self.params.ema_touch_points
        )
        if not touched:
            return []
        self._ema_armed = False
        trade = "long" if self._trend == "up" else "short"
        return [
            self._alert(
                "ema_pullback",
                tick,
                f"{self.label} pulled back to the {self.params.ema_period} EMA "
                f"({ema:.2f}) in a {self._trend}trend: a {trade} bounce. Untested.",
                f"Pullback to the {self.params.ema_period} EMA.",
                ema=round(ema, 2),
                trend=self._trend,
            )
        ]
