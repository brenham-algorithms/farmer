"""
Where price is against the noise area, computed with the noise_area strategy's own
code (seeded like the farmer), and what that allows:
  - inside: both directions;
  - above / below: the breakout direction only, unless fading the edge back inside;
  - at an edge (inside, within edge_points): a reversal zone back into the band.
The bands widen through the day (sigma is the average move from the open at each
minute), so the first minute's bands in context.start are narrow. Each of the
farmer's checkpoints repeats the bands: the first, where the farmer can first trade,
as context.checkpoint, the later ones as context.bands.
On a day the strategy doesn't trade (skip_dates, missing history, a contract change)
it says so once, at the first RTH minute close.

Judged on minute closes (the last trade of each minute), so a single trade through the
band doesn't flip it, and a change of side needs confirm_minutes closes in a row.
Only during RTH on days the strategy trades.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional, Protocol
from zoneinfo import ZoneInfo

from api.models import CoachNoiseParams
from core.session import trade_date
from core.types import Tick
from strategies.noise_area import Bands

from .alerts import Alert

CT = ZoneInfo("America/Chicago")
ALLOWS = {"inside": "both directions", "above": "longs only", "below": "shorts only"}


class BandSource(Protocol):
    def update(self, tick: Tick) -> None: ...

    def current_bands(self, tick: Tick) -> Optional[Bands]: ...

    def not_trading_reason(self, tick: Tick) -> Optional[str]: ...

    def checkpoint_number(self, tick: Tick) -> Optional[int]: ...


@dataclass
class NoiseState:
    side: str  # inside, above or below
    bands: Bands
    price: float


def _minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


class NoiseContext:
    def __init__(
        self, source: BandSource, params: CoachNoiseParams, label: str = "MNQ"
    ) -> None:
        self.source = source
        self.params = params
        self.label = label
        self.state: Optional[NoiseState] = None
        self._minute: Optional[datetime] = None
        self._last: Optional[Tick] = None
        self._pending: Optional[str] = None
        self._pending_count = 0
        self._edge_armed = {"upper": True, "lower": True}
        self._skip_announced: Optional[date] = None

    def on_tick(self, tick: Tick) -> List[Alert]:
        self.source.update(tick)
        alerts: List[Alert] = []
        minute = _minute(tick.t)
        if self._minute is not None and minute != self._minute and self._last:
            alerts = self._on_minute_close(self._last)
        self._minute, self._last = minute, tick
        return alerts

    def _side(self, price: float, bands: Bands) -> str:
        if price > bands.upper:
            return "above"
        if price < bands.lower:
            return "below"
        return "inside"

    def _alert(self, kind: str, tick: Tick, text: str, speech: str) -> Alert:
        assert self.state is not None
        b = self.state.bands
        return Alert(
            type=f"context.{kind}",
            t=tick.t,
            text=text,
            speech=speech,
            symbol=tick.symbol,
            data={
                "side": self.state.side,
                "price": tick.price,
                "upper": round(b.upper, 2),
                "lower": round(b.lower, 2),
                "vwap": None if b.vwap is None else round(b.vwap, 2),
            },
        )

    def _on_minute_close(self, tick: Tick) -> List[Alert]:
        bands = self.source.current_bands(tick)
        if bands is None:
            # Outside RTH or a day the strategy skips: start fresh next session
            self.state = None
            self._pending, self._pending_count = None, 0
            self._edge_armed = {"upper": True, "lower": True}
            return self._skip(tick)

        price = tick.price
        side = self._side(price, bands)
        up, lo = f"{bands.upper:.2f}", f"{bands.lower:.2f}"
        alerts: List[Alert] = []
        if self.state is None:
            self.state = NoiseState(side, bands, price)
            allows = ALLOWS[side]
            alerts.append(
                self._alert(
                    "start",
                    tick,
                    f"{self.label} noise area: upper {up}, lower {lo}. Price {price} "
                    f"is {side}: {allows}. The bands widen through the day.",
                    f"Noise area set. Price is {side}: {allows}.",
                )
            )
            return alerts + self._checkpoint(tick, up, lo)

        self.state.bands, self.state.price = bands, price
        if side != self.state.side:
            if side == self._pending:
                self._pending_count += 1
            else:
                self._pending, self._pending_count = side, 1
            if self._pending_count >= self.params.confirm_minutes:
                self.state.side = side
                self._pending, self._pending_count = None, 0
                self._edge_armed = {"upper": True, "lower": True}
                alerts.append(self._change(tick, side, up, lo))
        else:
            self._pending, self._pending_count = None, 0

        if self.state.side == "inside":
            alerts += self._edges(tick, bands)
        return alerts + self._checkpoint(tick, up, lo)

    def _checkpoint(self, tick: Tick, up: str, lo: str) -> List[Alert]:
        """The bands at a farmer checkpoint, judged on its minute close."""
        number = self.source.checkpoint_number(tick)
        if number is None:
            return []
        assert self.state is not None
        side, price = self.state.side, tick.price
        at = (
            tick.t.replace(second=0, microsecond=0) + timedelta(minutes=1)
        ).astimezone(CT)
        when = f"{at.hour % 12 or 12}:{at.minute:02d}"
        allows = ALLOWS[side]
        if number == 1:
            return [
                self._alert(
                    "checkpoint",
                    tick,
                    f"{self.label} noise area at the {when} checkpoint, the first the "
                    f"farmer trades: upper {up}, lower {lo}. Price {price} is {side}: "
                    f"{allows}.",
                    f"First noise checkpoint. Price is {side}: {allows}.",
                )
            ]
        return [
            self._alert(
                "bands",
                tick,
                f"{self.label} noise area at {when}: upper {up}, lower {lo}. Price "
                f"{price} is {side}.",
                f"Noise bands updated. Price is {side}.",
            )
        ]

    def _skip(self, tick: Tick) -> List[Alert]:
        """A context.skip alert, once a day, when the strategy isn't trading RTH."""
        reason = self.source.not_trading_reason(tick)
        day = trade_date(tick.t)
        if reason is None or self._skip_announced == day:
            return []
        self._skip_announced = day
        return [
            Alert(
                type="context.skip",
                t=tick.t,
                text=f"{self.label} noise area not trading today: {reason}.",
                speech="Noise area not trading today.",
                symbol=tick.symbol,
                data={"reason": reason, "price": tick.price},
            )
        ]

    def _change(self, tick: Tick, side: str, up: str, lo: str) -> Alert:
        if side == "above":
            return self._alert(
                "above",
                tick,
                f"{self.label} broke above the noise area ({up}): longs only, "
                "unless fading the edge back inside.",
                "Above the noise area. Longs only.",
            )
        if side == "below":
            return self._alert(
                "below",
                tick,
                f"{self.label} broke below the noise area ({lo}): shorts only, "
                "unless fading the edge back inside.",
                "Below the noise area. Shorts only.",
            )
        return self._alert(
            "inside",
            tick,
            f"{self.label} is back inside the noise area ({lo} - {up}): both "
            "directions.",
            "Back inside the noise area. Both directions.",
        )

    def _edges(self, tick: Tick, bands: Bands) -> List[Alert]:
        alerts: List[Alert] = []
        edge = self.params.edge_points
        for name, level in (("upper", bands.upper), ("lower", bands.lower)):
            distance = abs(level - tick.price)
            if distance <= edge and self._edge_armed[name]:
                self._edge_armed[name] = False
                alerts.append(
                    self._alert(
                        "edge",
                        tick,
                        f"{self.label} at the {name} edge of the noise area "
                        f"({level:.2f}, {distance:.1f} points away): a reversal "
                        "back inside, or a breakout.",
                        f"At the {name} noise edge.",
                    )
                )
            elif distance > 2 * edge:
                self._edge_armed[name] = True
        return alerts
