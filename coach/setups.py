"""
Farmer signals followed as setups. A signal event from a followed farmer calls the
setup; ticks then move it through statuses, each alerted once:
  - working: in its favor by working_points;
  - stalling: not working after stall_minutes;
  - failing: (noise_area) a minute close back inside the noise area, which is where
    the farmer exits at its next checkpoint;
  - failed: the signal's stop traded;
  - target: the signal's target traded;
  - done: the farmer closed the position (its fill), with the result.

The statuses' thresholds are starting points: step 4 of the plan measures them on 2025
data before they're trusted.
"""

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from api.models import CoachSignalParams
from core.types import Tick

from .alerts import Alert
from .noise import NoiseContext

# Extra text for a called setup (the sizing hint), given the time
Hint = Callable[[datetime], Optional[str]]


@dataclass
class Setup:
    id: str
    farmer: str
    direction: str  # LONG or SHORT
    entry: float
    stop: Optional[float]
    target: Optional[float]
    called: datetime
    symbol: Optional[str]
    best: float = 0.0  # Most points in its favor
    worst: float = 0.0  # Most points against it (negative)
    statuses: Set[str] = field(default_factory=set)
    last_minute: Optional[datetime] = None

    @property
    def sign(self) -> int:
        return 1 if self.direction == "LONG" else -1

    def points(self, price: float) -> float:
        return round(self.sign * (price - self.entry), 2)

    @property
    def name(self) -> str:
        return f"{self.farmer} {self.direction}"


def _parse_t(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _nonzero(value: Any) -> Optional[float]:
    return float(value) if value else None


class SetupTracker:
    def __init__(
        self,
        params: CoachSignalParams,
        noise: Optional[NoiseContext] = None,
        noise_farmer: Optional[str] = None,
        hint: Optional[Hint] = None,
    ) -> None:
        self.params = params
        self.noise = noise
        self.noise_farmer = noise_farmer
        self.hint = hint
        # By (farmer, direction): when a farmer flips, the new signal is journaled
        # before the old position's closing fill
        self.active: Dict[Tuple[str, str], Setup] = {}
        self._ids = itertools.count(1)

    # Farmer events

    def on_event(self, event: Dict[str, Any]) -> List[Alert]:
        farmer = event.get("farmer")
        if farmer not in self.params.farmers:
            return []
        kind = event.get("type")
        if kind == "signal" and event.get("kind") == "Signal":
            return [self._call(event)]
        if kind == "fill" and event.get("action") == "close":
            setup = self.active.pop((str(farmer), str(event.get("direction"))), None)
            if setup is not None:
                return [self._done(setup, event)]
        return []

    def _call(self, event: Dict[str, Any]) -> Alert:
        t = _parse_t(event["t"])
        farmer = str(event["farmer"])
        setup = Setup(
            id=f"{farmer}-{t.strftime('%Y%m%d%H%M%S')}-{next(self._ids)}",
            farmer=farmer,
            direction=event["direction"],
            entry=float(event["entry"]),
            stop=_nonzero(event.get("stop_target")),
            target=_nonzero(event.get("profit_target")),
            called=t,
            symbol=event.get("symbol"),
        )
        self.active[(farmer, setup.direction)] = setup
        parts = [f"{setup.name} setup at {setup.entry}"]
        if setup.stop is not None:
            parts.append(f"stop {setup.stop}")
        if setup.target is not None:
            parts.append(f"target {setup.target}")
        text = ", ".join(parts) + "."
        if self.hint is not None:
            extra = self.hint(t)
            if extra:
                text += f" {extra}."
        word = "Long" if setup.sign > 0 else "Short"
        return self._alert(setup, "called", t, text, f"{word} setup, {farmer}.")

    def _done(self, setup: Setup, event: Dict[str, Any]) -> Alert:
        t = _parse_t(event["t"])
        price = float(event["price"])
        points = setup.points(price)
        pnl = event.get("pnl")
        result = f"{points:+.2f} points" + (
            f" (${pnl:+.2f} on its size)" if pnl is not None else ""
        )
        text = (
            f"{setup.name} closed at {price}: {result}. Best {setup.best:+.2f}, "
            f"worst {setup.worst:+.2f}."
        )
        word = "won" if points > 0 else "lost" if points < 0 else "scratched"
        return self._alert(
            setup,
            "done",
            t,
            text,
            f"{setup.farmer} closed, {word} {abs(points):.0f} points.",
            {"exit": price, "points": points},
        )

    # Ticks

    def on_tick(self, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        for setup in list(self.active.values()):
            if setup.symbol is not None and tick.symbol != setup.symbol:
                continue
            alerts += self._update(setup, tick)
        return alerts

    def _update(self, setup: Setup, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        price = tick.price
        points = setup.points(price)
        setup.best = max(setup.best, points)
        setup.worst = min(setup.worst, points)

        if (
            setup.stop is not None
            and "failed" not in setup.statuses
            and setup.sign * (price - setup.stop) <= 0
        ):
            alerts.append(
                self._status(
                    setup,
                    "failed",
                    tick,
                    f"{setup.name} stop {setup.stop} traded: the setup failed, "
                    f"{points:+.2f} points.",
                    f"{setup.farmer} stop hit. Setup failed.",
                )
            )
        if (
            setup.target is not None
            and "target" not in setup.statuses
            and setup.sign * (price - setup.target) >= 0
        ):
            alerts.append(
                self._status(
                    setup,
                    "target",
                    tick,
                    f"{setup.name} reached its target {setup.target}: "
                    f"{points:+.2f} points.",
                    f"{setup.farmer} target reached.",
                )
            )
        if points >= self.params.working_points and "working" not in setup.statuses:
            hold = (
                "hold while it stays outside the noise area"
                if setup.farmer == self.noise_farmer
                else "hold while the structure holds"
            )
            alerts.append(
                self._status(
                    setup,
                    "working",
                    tick,
                    f"{setup.name} working: {points:+.2f} points, {hold}.",
                    f"{setup.farmer} working. Hold.",
                )
            )

        minute = tick.t.replace(second=0, microsecond=0)
        if setup.last_minute is not None and minute != setup.last_minute:
            alerts += self._minute_checks(setup, tick)
        setup.last_minute = minute
        return alerts

    def _minute_checks(self, setup: Setup, tick: Tick) -> List[Alert]:
        alerts: List[Alert] = []
        elapsed = (tick.t - setup.called).total_seconds() / 60
        if (
            elapsed >= self.params.stall_minutes
            and setup.best < self.params.working_points
            and not setup.statuses & {"working", "stalling", "failed"}
        ):
            alerts.append(
                self._status(
                    setup,
                    "stalling",
                    tick,
                    f"{setup.name} stalling: best {setup.best:+.2f} points after "
                    f"{elapsed:.0f} minutes, now {setup.points(tick.price):+.2f}. "
                    "Tighten up or take a partial.",
                    f"{setup.farmer} stalling.",
                )
            )
        state = self.noise.state if self.noise is not None else None
        if (
            setup.farmer == self.noise_farmer
            and state is not None
            and "failing" not in setup.statuses
            and (
                (setup.sign > 0 and state.side != "above")
                or (setup.sign < 0 and state.side != "below")
            )
        ):
            alerts.append(
                self._status(
                    setup,
                    "failing",
                    tick,
                    f"{setup.name} back inside the noise area "
                    f"({state.bands.lower:.2f} - {state.bands.upper:.2f}), "
                    f"{setup.points(tick.price):+.2f} points: the setup is failing. "
                    "The farmer exits at its next checkpoint if it stays inside.",
                    f"{setup.farmer} back inside the band. Setup failing.",
                )
            )
        return alerts

    def _status(
        self, setup: Setup, status: str, tick: Tick, text: str, speech: str
    ) -> Alert:
        setup.statuses.add(status)
        return self._alert(
            setup,
            status,
            tick.t,
            text,
            speech,
            {"price": tick.price, "points": setup.points(tick.price)},
        )

    def _alert(
        self,
        setup: Setup,
        status: str,
        t: datetime,
        text: str,
        speech: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> Alert:
        return Alert(
            type=f"setup.{status}",
            t=t if t.tzinfo else t.replace(tzinfo=timezone.utc),
            text=text,
            speech=speech,
            symbol=setup.symbol,
            setup_id=setup.id,
            data={
                "farmer": setup.farmer,
                "direction": setup.direction,
                "entry": setup.entry,
                "stop": setup.stop,
                "target": setup.target,
                "best": setup.best,
                "worst": setup.worst,
                **(data or {}),
            },
        )
