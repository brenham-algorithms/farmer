"""
Structured journal: one JSON object per line in {journal_dir}/{trade_date}.jsonl, one
file per trading session (core.session.trade_date, dated by tick time).

Events every farmer writes:
  - start / stop: the process started (with the strategy params) or stopped.
  - fill: open, add, cut or close of the paper (or live) position.
  - resume: a paper position restored after a restart with its original entry
    (Position.resumed), not a new fill. Its trade's PnL counts from that entry.
  - trade: a position went back to flat (round-trip summary).
  - session_summary: written when the first tick of the next session arrives.

Strategies can write their own events with journal.record(type, t, **fields), e.g.
day_type_monitor's day_type_change / day_type_snapshot / day_type_summary.

  - signal: the strategy's check() returned a signal (journal_signals), whether or not
    the handler acted on it.

With a publisher, every event is also published as the same JSON line to the Redis
channel farmer:events:{farmer} (events_channel), for the coach and anything else that
wants the events live. Publishing never raises: a failure is logged and the event is
still written to the file.

Fills are reconstructed by JournalingHandler, which wraps a strategy's handler and
compares state.position and state.total_pnl before and after each tick, so no strategy
or Position code needs to know about the journal. Fills and trades are the source of
truth: a farmer restarted mid-session writes a session_summary covering only the ticks
it saw (see started_mid_session), so aggregate fills when that matters.
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from core.session import session_open, trade_date
from core.types import Position, Tick

if TYPE_CHECKING:
    from tickers import TickerState

Handler = Callable[[Tick, logging.Logger, "TickerState"], None]

# publish(channel, message), e.g. redis.Redis.publish
Publisher = Callable[[str, str], Any]

EVENTS_CHANNEL_PREFIX = "farmer:events:"

_log = logging.getLogger(__name__)


def events_channel(farmer: str) -> str:
    return f"{EVENTS_CHANNEL_PREFIX}{farmer}"


def _iso(t: datetime) -> str:
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return _iso(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    return str(obj)


def _clean(value: Any) -> Any:
    """NaN and infinity aren't valid JSON: write them as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


class Journal:
    """
    Appends events to {journal_dir}/{trade_date}.jsonl and, with a publisher, publishes
    them to events_channel(farmer). With neither every call is a no-op, so strategies
    can always call record() (backtests pass no journal).
    """

    def __init__(
        self,
        journal_dir: Optional[str],
        farmer: str = "",
        publisher: Optional[Publisher] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.journal_dir = journal_dir
        self.farmer = farmer
        self.publisher = publisher
        self.channel = events_channel(farmer)
        self.logger = logger or _log
        self._publish_failing = False
        if journal_dir:
            os.makedirs(journal_dir, exist_ok=True)

    @classmethod
    def null(cls) -> "Journal":
        return cls(None)

    @property
    def enabled(self) -> bool:
        return self.journal_dir is not None or self.publisher is not None

    def path_for(self, d: date) -> str:
        assert self.journal_dir is not None
        return os.path.join(self.journal_dir, f"{d.isoformat()}.jsonl")

    def record(self, type: str, t: datetime, **fields: Any) -> None:
        if not self.enabled:
            return
        d = trade_date(t)
        event = {
            "type": type,
            "t": _iso(t),
            "trade_date": d.isoformat(),
            "farmer": self.farmer,
            **_clean(fields),
        }
        line = json.dumps(event, default=_json_default, allow_nan=False)
        # Publish first: a file write that fails shouldn't also cost the live event
        if self.publisher is not None:
            self._publish(line)
        if self.journal_dir:
            # Open per event: there are only a handful per session, and this survives
            # anything happening to the file between events
            with open(self.path_for(d), "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def _publish(self, line: str) -> None:
        assert self.publisher is not None
        try:
            self.publisher(self.channel, line)
        except Exception as e:
            # Log once per outage, not on every event while Redis is down
            if not self._publish_failing:
                self.logger.error(f"journal: publish to {self.channel} failed: {e}")
            self._publish_failing = True
            return
        if self._publish_failing:
            self.logger.info(f"journal: publishing to {self.channel} again")
            self._publish_failing = False


def journal_signals(strategy: Any, journal: Journal) -> None:
    """
    Wrap strategy.check so every signal it returns is journaled as a "signal" event
    (with the signal class name as kind, e.g. Signal or AddSignal). Handlers look up
    strategy.check on the instance, so they call the wrapper without knowing about it.
    """
    check = strategy.check

    def journaled_check(tick: Tick, *args: Any, **kwargs: Any) -> Any:
        result = check(tick, *args, **kwargs)
        if result is not None:
            try:
                fields = (
                    asdict(result)
                    if is_dataclass(result) and not isinstance(result, type)
                    else {}
                )
                fields.pop("timestamp", None)
                journal.record(
                    "signal",
                    tick.t,
                    kind=type(result).__name__,
                    symbol=tick.symbol,
                    price=tick.price,
                    **fields,
                )
            except Exception:
                journal.logger.exception("journal: failed to record a signal")
        return result

    strategy.check = journaled_check


# (price, size) for each entry, oldest first
Entries = List[Tuple[float, int]]


@dataclass
class _PositionSnapshot:
    # The Position object itself, used only to tell whether the handler changed the
    # existing position or replaced it with a new one. Holding the reference (rather
    # than its id()) keeps the object alive until the before/after comparison is done,
    # so a new Position created on the same tick can never reuse its memory address
    # and be mistaken for it.
    position: Position = field(repr=False, compare=False)
    direction: str
    entries: Entries
    tick_size: float
    tick_value: float

    @classmethod
    def of(cls, position: Optional[Position]) -> Optional["_PositionSnapshot"]:
        if position is None or not position.entries:
            return None
        return cls(
            position=position,
            direction=position.direction,
            entries=[(e.price, e.size) for e in position.entries],
            tick_size=position.tick_size,
            tick_value=position.tick_value,
        )

    @property
    def contracts(self) -> int:
        return sum(size for _, size in self.entries)


def _avg(entries: Entries) -> float:
    size = sum(s for _, s in entries)
    return sum(p * s for p, s in entries) / size if size else 0.0


def _exit_price(
    direction: str, removed: Entries, pnl: float, tick_size: float, tick_value: float
) -> float:
    """The price that produces pnl when closing the removed entries."""
    size = sum(s for _, s in removed)
    if size == 0 or tick_value == 0:
        return _avg(removed)
    points = pnl * tick_size / (tick_value * size)
    avg = _avg(removed)
    return round(avg + points if direction == "LONG" else avg - points, 6)


def _diff(before: Entries, after: Entries) -> Tuple[Entries, Entries]:
    """
    Entries removed from and added to a position between two snapshots. Position.cut
    reduces LIFO (the last entries first, possibly part of one) and Position.add appends.
    """
    k = 0
    while k < len(before) and k < len(after) and before[k] == after[k]:
        k += 1
    removed, added = before[k:], after[k:]
    # A partial cut leaves the entry at k with the same price and a smaller size
    if (
        k < len(before)
        and k < len(after)
        and before[k][0] == after[k][0]
        and after[k][1] < before[k][1]
    ):
        removed = [(before[k][0], before[k][1] - after[k][1])] + before[k + 1 :]
        added = after[k + 1 :]
    return removed, added


@dataclass
class _SessionStats:
    trade_date: date
    started_mid_session: bool
    first_tick: Optional[datetime] = None
    last_tick: Optional[datetime] = None
    ticks: int = 0
    max_tick_gap_s: float = 0.0
    realized_pnl: float = 0.0
    fills: int = 0
    contracts_closed: int = 0
    trades: int = 0
    wins: int = 0
    losses: int = 0
    max_contracts: int = 0
    peak_pnl: float = 0.0
    max_drawdown: float = 0.0

    def on_tick(self, t: datetime) -> None:
        if self.first_tick is None:
            self.first_tick = t
        if self.last_tick is not None:
            gap = (t - self.last_tick).total_seconds()
            self.max_tick_gap_s = max(self.max_tick_gap_s, gap)
        self.last_tick = t
        self.ticks += 1

    def on_pnl(self, pnl: float) -> None:
        self.realized_pnl = round(self.realized_pnl + pnl, 2)
        self.peak_pnl = max(self.peak_pnl, self.realized_pnl)
        self.max_drawdown = round(
            max(self.max_drawdown, self.peak_pnl - self.realized_pnl), 2
        )

    def as_fields(self) -> Dict[str, Any]:
        return {
            "session_date": self.trade_date.isoformat(),
            "started_mid_session": self.started_mid_session,
            "first_tick": self.first_tick,
            "last_tick": self.last_tick,
            "ticks": self.ticks,
            "max_tick_gap_s": round(self.max_tick_gap_s, 3),
            "realized_pnl": self.realized_pnl,
            "fills": self.fills,
            "contracts_closed": self.contracts_closed,
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.losses,
            "max_contracts": self.max_contracts,
            "max_drawdown": self.max_drawdown,
        }


@dataclass
class _OpenTrade:
    trade_id: int
    direction: str
    opened: datetime
    pnl: float = 0.0
    max_contracts: int = 0
    contracts_closed: int = 0
    entries: Entries = field(default_factory=list)


class JournalingHandler:
    """
    Wraps a strategy handler and journals what it did to the position on each tick.
    Use it in place of the handler; call start() before the first tick and stop() on
    shutdown.
    """

    def __init__(
        self,
        handler: Handler,
        journal: Journal,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.handler = handler
        self.journal = journal
        self.now = now
        self.started_at = now()
        self.session: Optional[_SessionStats] = None
        self.trade: Optional[_OpenTrade] = None
        self.next_trade_id = 1
        self.last_price: Optional[float] = None

    # Lifecycle

    def start(self, **fields: Any) -> None:
        self.started_at = self.now()
        self.journal.record("start", self.started_at, **fields)

    def stop(self, state: "TickerState", reason: str = "shutdown") -> None:
        fields: Dict[str, Any] = {
            "reason": reason,
            "open_position": self._open_position(state),
        }
        if self.session is not None:
            fields["session_so_far"] = self.session.as_fields()
        self.journal.record("stop", self.now(), **fields)

    # Per tick

    def __call__(self, tick: Tick, logger: logging.Logger, state: "TickerState"):
        # Journaling must never stop the strategy, so everything the wrapper does
        # before and after the handler is guarded, and the handler always runs. If the
        # pre-handler step fails there is no "before" snapshot to compare against, so
        # this tick's position changes go unjournaled (logged as an error instead).
        before: Optional[_PositionSnapshot] = None
        pnl_before = 0.0
        prepared = False
        try:
            self._roll(tick, state, logger)
            assert self.session is not None
            self.session.on_tick(tick.t)
            before = _PositionSnapshot.of(state.position)
            pnl_before = state.total_pnl
            prepared = True
        except Exception:
            logger.exception("journal: failed before running the handler")

        self.handler(tick, logger, state)

        if prepared:
            try:
                after = _PositionSnapshot.of(state.position)
                pnl = round(state.total_pnl - pnl_before, 2)
                self._journal_changes(tick, before, after, pnl)
            except Exception:
                logger.exception("journal: failed to record position changes")
        self.last_price = tick.price

    def _roll(self, tick: Tick, state: "TickerState", logger: logging.Logger) -> None:
        d = trade_date(tick.t)
        if self.session is not None and self.session.trade_date == d:
            return

        # Start the new session before writing the old one's summary, so a failed
        # write loses only that summary instead of being retried (and failing) on
        # every tick of the new session.
        finished = self.session
        self.session = _SessionStats(
            trade_date=d, started_mid_session=self.started_at > session_open(d)
        )
        if finished is not None:
            try:
                self._write_summary(finished, state)
            except Exception:
                logger.exception(
                    "journal: failed to write session_summary for %s",
                    finished.trade_date,
                )

    def _write_summary(self, session: _SessionStats, state: "TickerState") -> None:
        assert session.last_tick is not None
        self.journal.record(
            "session_summary",
            session.last_tick,
            **session.as_fields(),
            open_position=self._open_position(state),
        )

    def _open_position(self, state: "TickerState") -> Optional[Dict[str, Any]]:
        snap = _PositionSnapshot.of(state.position)
        if snap is None:
            return None
        avg = _avg(snap.entries)
        unrealized = None
        if self.last_price is not None:
            sign = 1 if snap.direction == "LONG" else -1
            unrealized = round(
                sign
                * (self.last_price - avg)
                / snap.tick_size
                * snap.tick_value
                * snap.contracts,
                2,
            )
        return {
            "direction": snap.direction,
            "contracts": snap.contracts,
            "avg_price": round(avg, 6),
            "last_price": self.last_price,
            "unrealized_pnl": unrealized,
            "trade_id": self.trade.trade_id if self.trade else None,
        }

    def _journal_changes(
        self,
        tick: Tick,
        before: Optional[_PositionSnapshot],
        after: Optional[_PositionSnapshot],
        pnl: float,
    ) -> None:
        same = (
            before is not None
            and after is not None
            and before.position is after.position
        )

        if before is not None:
            # A new Position object (or none) means the old one was closed out
            removed, added = (
                _diff(before.entries, after.entries)  # type: ignore[union-attr]
                if same
                else (before.entries, [])
            )
            if removed:
                remaining = after.contracts if same else 0  # type: ignore[union-attr]
                self._exit(tick, before, removed, pnl, remaining)
                pnl = 0.0
            if same and added:
                self._entry(tick, after, added, "add")  # type: ignore[arg-type]

        if after is not None and not same:
            if after.position.resumed:
                self._resume(tick, after)
            else:
                self._entry(tick, after, after.entries, "open")

        if pnl != 0.0:
            # PnL with no position change: the handler booked it some other way
            assert self.session is not None
            self.session.on_pnl(pnl)
            self.journal.record("pnl", tick.t, pnl=pnl, note="no position change")

    def _resume(self, tick: Tick, snap: _PositionSnapshot) -> None:
        assert self.session is not None
        position = snap.position
        self.trade = _OpenTrade(
            trade_id=self.next_trade_id,
            direction=snap.direction,
            opened=position.timestamp,
            max_contracts=snap.contracts,
            entries=list(snap.entries),
        )
        self.next_trade_id += 1
        self.session.max_contracts = max(self.session.max_contracts, snap.contracts)
        self.journal.record(
            "resume",
            tick.t,
            direction=snap.direction,
            contracts=snap.contracts,
            avg_price=round(_avg(snap.entries), 6),
            opened=position.timestamp,
            stop_loss=position.stop_loss or None,
            take_profit=position.take_profit or None,
            price=tick.price,
            trade_id=self.trade.trade_id,
            symbol=tick.symbol,
        )

    def _entry(
        self, tick: Tick, snap: _PositionSnapshot, added: Entries, action: str
    ) -> None:
        assert self.session is not None
        if action == "open":
            self.trade = _OpenTrade(
                trade_id=self.next_trade_id, direction=snap.direction, opened=tick.t
            )
            self.next_trade_id += 1
        for price, size in added:
            self.session.fills += 1
            self.journal.record(
                "fill",
                tick.t,
                action=action,
                direction=snap.direction,
                side="BUY" if snap.direction == "LONG" else "SELL",
                size=size,
                price=price,
                pnl=None,
                position_after=snap.contracts,
                trade_id=self.trade.trade_id if self.trade else None,
                symbol=tick.symbol,
            )
            action = "add"  # several entries at once: the first opens, the rest add
        if self.trade is not None:
            self.trade.entries.extend(added)
            self.trade.max_contracts = max(self.trade.max_contracts, snap.contracts)
        self.session.max_contracts = max(self.session.max_contracts, snap.contracts)

    def _exit(
        self,
        tick: Tick,
        before: _PositionSnapshot,
        removed: Entries,
        pnl: float,
        remaining: int,
    ) -> None:
        assert self.session is not None
        size = sum(s for _, s in removed)
        price = _exit_price(
            before.direction, removed, pnl, before.tick_size, before.tick_value
        )
        self.session.fills += 1
        self.session.contracts_closed += size
        self.session.on_pnl(pnl)
        self.journal.record(
            "fill",
            tick.t,
            action="close" if remaining == 0 else "cut",
            direction=before.direction,
            side="SELL" if before.direction == "LONG" else "BUY",
            size=size,
            price=price,
            pnl=pnl,
            position_after=remaining,
            trade_id=self.trade.trade_id if self.trade else None,
            symbol=tick.symbol,
        )

        if self.trade is None:
            # The position was open before this process started tracking it
            return
        self.trade.pnl = round(self.trade.pnl + pnl, 2)
        self.trade.contracts_closed += size
        if remaining == 0:
            self.session.trades += 1
            if self.trade.pnl > 0:
                self.session.wins += 1
            elif self.trade.pnl < 0:
                self.session.losses += 1
            self.journal.record(
                "trade",
                tick.t,
                trade_id=self.trade.trade_id,
                direction=self.trade.direction,
                opened=self.trade.opened,
                closed=tick.t,
                duration_s=round((tick.t - self.trade.opened).total_seconds(), 3),
                avg_entry=round(_avg(self.trade.entries), 6),
                max_contracts=self.trade.max_contracts,
                contracts_closed=self.trade.contracts_closed,
                pnl=self.trade.pnl,
                symbol=tick.symbol,
            )
            self.trade = None
