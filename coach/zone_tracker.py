"""
Zones followed live (RTH only): built from 1-minute candles every rebuild_minutes, the
nearest zones_per_side below price (support: long) and above (resistance: short) are
watched, and each zone's first touch of the day goes through these statuses, each
alerted once:
  - approaching: within approach_atr 5-minute ATRs of the near edge;
  - entered: traded into the zone, the scale-in window;
  - swept: traded through the far edge. Needs a reclaim: unreclaimed sweeps bounced
    11-37% of the time in testing, against about two thirds for all first touches;
  - reclaimed: after a sweep, a 1-minute close back inside the zone. About even odds
    from there (52-61% in testing);
  - held: target_points beyond the near edge;
  - failed: target_points beyond the far edge.
held and failed are the outcome the zones were tested on (coach/eval_zones.py:
retest zones held 66-68% of first touches in 2024-2026, random bands 60-63%). Later
touches of a zone weren't tested, so a zone is followed once a day.
"""

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set

import pandas as pd

from api.models import CoachZoneParams
from core.session import CHICAGO
from core.types import Tick

from .alerts import Alert
from .candles import MinuteCandles, Row
from .noise import NoiseContext
from .zones import RTH_CLOSE, RTH_OPEN, Zone, zones_at, zones_near

# The 5-minute ATR at a time, if known
AtrSource = Callable[[datetime], Optional[float]]
# Zones from 1-minute candles before a time (coach/zones.py zones_at)
ZoneBuilder = Callable[[pd.DataFrame, datetime, CoachZoneParams], List[Zone]]


@dataclass
class ZoneSetup:
    id: str
    zone: Zone
    support: bool
    statuses: Set[str] = field(default_factory=set)
    swept: float = 0.0  # Deepest trade past the far edge

    @property
    def word(self) -> str:
        return "support" if self.support else "resistance"

    @property
    def near(self) -> float:
        return self.zone.high if self.support else self.zone.low

    @property
    def far(self) -> float:
        return self.zone.low if self.support else self.zone.high

    @property
    def touched(self) -> bool:
        return "entered" in self.statuses

    @property
    def done(self) -> bool:
        return bool({"held", "failed"} & self.statuses)

    def bounds(self) -> str:
        return f"{self.zone.low:.2f}-{self.zone.high:.2f}"


def _overlaps(a: Zone, b: Zone) -> bool:
    return a.low <= b.high and b.low <= a.high


def _in_rth(t: datetime) -> bool:
    clock = t.astimezone(CHICAGO).time()
    return RTH_OPEN <= clock < RTH_CLOSE


class ZoneTracker:
    def __init__(
        self,
        params: CoachZoneParams,
        candles: MinuteCandles,
        noise: Optional[NoiseContext] = None,
        atr: Optional[AtrSource] = None,
        label: str = "MNQ",
        build: ZoneBuilder = zones_at,
    ) -> None:
        self.params = params
        self.build = build
        self.candles = candles
        self.noise = noise
        self.atr = atr
        self.label = label
        self.zones: List[Zone] = []  # The shortlist, as last built
        self._announced: List[Zone] = []  # Zones already in a zones.list today
        self._listed = False  # A zones.list was sent today
        self.setups: List[ZoneSetup] = []
        self._used: List[Zone] = []  # Zones already followed today
        self._day: Optional[object] = None
        self._built: Optional[datetime] = None
        self._ids = itertools.count(1)

    # Ticks

    def on_tick(self, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        closed = self.candles.on_tick(tick)
        if closed is not None:
            alerts += self._on_minute_close(closed, tick)
        if _in_rth(tick.t):
            for setup in list(self.setups):
                alerts += self._on_price(setup, tick)
        return alerts

    def _on_minute_close(self, bar: Row, tick: Tick) -> List[Alert]:
        now = bar[0] + timedelta(minutes=1)
        if not _in_rth(bar[0]):
            if self.setups or self.zones or self._listed:
                self.setups, self.zones, self._used = [], [], []
                self._announced, self._listed = [], False
            return []
        alerts: List[Alert] = []
        for setup in self.setups:
            alerts += self._on_close(setup, bar, tick)
        self.setups = [s for s in self.setups if not s.done]
        due = self._built is None or now - self._built >= timedelta(
            minutes=self.params.rebuild_minutes
        )
        day = now.astimezone(CHICAGO).date()
        if due or self._day != day:
            self._day, self._built = day, now
            alerts += self._rebuild(now, bar[4], tick)
        return alerts

    def _rebuild(self, now: datetime, price: float, tick: Tick) -> List[Alert]:
        zones = self.build(self.candles.frame(), now, self.params)
        below, above = zones_near(zones, price, self.params.zones_per_side)
        shortlist = below + above
        # Untouched setups follow the new zones, keeping their id and statuses when
        # the zone is the same one rebuilt; touched ones run to their outcome
        busy = [s.zone for s in self.setups if s.touched] + self._used
        waiting = [s for s in self.setups if not s.touched]
        self.setups = [s for s in self.setups if s.touched]
        for zone in shortlist:
            if any(_overlaps(zone, z) for z in busy):
                continue
            support = zone.high < price
            same = next(
                (
                    s
                    for s in waiting
                    if s.support == support and _overlaps(s.zone, zone)
                ),
                None,
            )
            if same is not None:
                waiting.remove(same)
                same.zone = zone
                self.setups.append(same)
            else:
                self.setups.append(ZoneSetup(self._new_id(now), zone, support))
        # Announced at the first build of the day, then only when a new zone appears
        # (not when one drops off the list, e.g. because price is inside it)
        new = [
            z for z in shortlist if not any(_overlaps(z, a) for a in self._announced)
        ]
        self.zones = shortlist
        self._announced += new
        if self._listed and not new:
            return []
        self._listed = True
        return [self._list_alert(tick, below, above, price, new)]

    def _new_id(self, now: datetime) -> str:
        return f"zone-{now.strftime('%Y%m%d%H%M')}-{next(self._ids)}"

    def _list_alert(
        self,
        tick: Tick,
        below: List[Zone],
        above: List[Zone],
        price: float,
        new: List[Zone],
    ) -> Alert:
        def side(zones: List[Zone]) -> str:
            return "; ".join(z.describe() for z in zones) if zones else "none nearby"

        text = (
            f"{self.label} zones. Resistance: {side(above)}. "
            f"Support: {side(below)}. Price {price}."
        )
        return Alert(
            type="zones.list",
            t=tick.t,
            text=text,
            speech="Zones updated.",
            symbol=tick.symbol,
            data={
                "price": price,
                # new: not in an earlier zones.list today
                "support": [{**_zone_data(z), "new": z in new} for z in below],
                "resistance": [{**_zone_data(z), "new": z in new} for z in above],
            },
        )

    # Statuses

    def _approach_distance(self, t: datetime) -> float:
        atr = self.atr(t) if self.atr is not None else None
        if atr is None:
            return self.params.approach_points
        return self.params.approach_atr * atr

    def _on_price(self, s: ZoneSetup, tick: Tick) -> List[Alert]:
        price, target = tick.price, self.params.target_points
        sign = 1 if s.support else -1
        alerts: List[Alert] = []
        if not s.touched:
            distance = sign * (price - s.near)
            if distance <= 0:
                alerts.append(self._entered(s, tick))
            elif (
                distance <= self._approach_distance(tick.t)
                and "approaching" not in s.statuses
            ):
                alerts.append(self._approaching(s, tick, distance))
            if not s.touched:
                return alerts
        if s.done:
            return alerts
        past_far = sign * (s.far - price)  # > 0 once through the far edge
        if past_far >= target:
            alerts.append(self._failed(s, tick))
        elif sign * (price - s.near) >= target:
            alerts.append(self._held(s, tick))
        elif past_far > 0:
            s.swept = max(s.swept, past_far)
            if "swept" not in s.statuses:
                alerts.append(self._swept(s, tick))
        return alerts

    def _on_close(self, s: ZoneSetup, bar: Row, tick: Tick) -> List[Alert]:
        """A sweep is reclaimed by a 1-minute close back inside the zone."""
        if "swept" not in s.statuses or "reclaimed" in s.statuses or s.done:
            return []
        close = bar[4]
        inside = close >= s.far if s.support else close <= s.far
        return [self._reclaimed(s, tick, close)] if inside else []

    def _direction(self, s: ZoneSetup) -> str:
        """Whether the zone's trade agrees with the noise area."""
        state = self.noise.state if self.noise is not None else None
        if state is None or state.side == "inside":
            return ""
        if (state.side == "above") == s.support:
            return " With the noise direction."
        return " Against the noise direction: a fade only at the band edge."

    def _status(
        self, s: ZoneSetup, status: str, tick: Tick, text: str, speech: str
    ) -> Alert:
        s.statuses.add(status)
        return Alert(
            type=f"zone.{status}",
            t=tick.t,
            text=text,
            speech=speech,
            symbol=tick.symbol,
            setup_id=s.id,
            data={
                "side": s.word,
                "direction": "LONG" if s.support else "SHORT",
                "price": tick.price,
                **_zone_data(s.zone),
                "swept": round(s.swept, 2),
            },
        )

    def _approaching(self, s: ZoneSetup, tick: Tick, distance: float) -> Alert:
        trade = "long" if s.support else "short"
        return self._status(
            s,
            "approaching",
            tick,
            f"{self.label} approaching {s.word} {s.zone.describe()}, "
            f"{distance:.1f} points away: a {trade} zone.{self._direction(s)}",
            f"Approaching {s.word}.",
        )

    def _entered(self, s: ZoneSetup, tick: Tick) -> Alert:
        self._used.append(s.zone)
        s.statuses.add("approaching")
        return self._status(
            s,
            "entered",
            tick,
            f"{self.label} in {s.word} {s.bounds()}: the scale-in window. First "
            f"touches of zones like this held about two times in three in testing."
            f"{self._direction(s)}",
            f"In the {s.word} zone.",
        )

    def _swept(self, s: ZoneSetup, tick: Tick) -> Alert:
        edge = f"{s.far:.2f}"
        return self._status(
            s,
            "swept",
            tick,
            f"{self.label} swept {s.word} {s.bounds()} ({tick.price}): needs a "
            f"reclaim, a 1-minute close back inside {edge}. Unreclaimed sweeps "
            "usually fail.",
            f"{s.word.capitalize()} swept. Needs a reclaim.",
        )

    def _reclaimed(self, s: ZoneSetup, tick: Tick, close: float) -> Alert:
        return self._status(
            s,
            "reclaimed",
            tick,
            f"{self.label} reclaimed {s.word} {s.bounds()} after a {s.swept:.1f}-point "
            f"sweep (close {close}): about even odds from here.",
            f"{s.word.capitalize()} reclaimed. About even odds.",
        )

    def _held(self, s: ZoneSetup, tick: Tick) -> Alert:
        return self._status(
            s,
            "held",
            tick,
            f"{self.label} {s.word} {s.bounds()} held: "
            f"{self.params.target_points:.0f} points off the zone ({tick.price}).",
            f"{s.word.capitalize()} held.",
        )

    def _failed(self, s: ZoneSetup, tick: Tick) -> Alert:
        return self._status(
            s,
            "failed",
            tick,
            f"{self.label} {s.word} {s.bounds()} failed: "
            f"{self.params.target_points:.0f} points through ({tick.price}). Exit.",
            f"{s.word.capitalize()} failed. Exit.",
        )


def _zone_data(z: Zone) -> Dict[str, object]:
    return {
        "low": round(z.low, 2),
        "high": round(z.high, 2),
        "score": round(z.score, 1),
        "reasons": z.reasons(),
    }
