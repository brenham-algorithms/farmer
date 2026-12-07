import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from colorama import Fore

from api.models import OrbParams
from config import log_with_color
from core.types import Entry, Position, Signal, Tick
from tickers import TickerState


@dataclass
class _Session:
    day: date  # Chicago date
    symbol: Optional[str]
    open: float
    open_valid: bool  # The first trade arrived close enough to the open
    first_t: datetime
    last_t: datetime
    high: float
    low: float
    close: float

    # Opening range, complete once a price arrives after the window
    or_high: float
    or_low: float
    or_close: float
    or_complete: bool = False

    # The sides still waiting for a breakout, as (direction, level). Emptied once a trade
    # is taken, a side breaks during seeding, or the day is skipped.
    armed: List[Tuple[str, float]] = field(default_factory=list)
    stop_distance: Optional[float] = None  # "atr" mode, fixed when the OR completes

    @property
    def minutes(self) -> float:
        return (self.last_t - self.first_t).total_seconds() / 60


class OpeningRangeBreakout:
    """
    Opening range breakout as published by Zarattini, Barbon & Aziz (2024), "A Profitable
    Day Trading Strategy For The U.S. Equity Market", applied to one futures contract:

      - The opening range (OR) is the first or_minutes (5) of the RTH session.
      - If the OR candle closed up, place a buy stop at the OR high; if it closed down, a
        sell stop at the OR low; if it closed flat (a doji), don't trade. With
        follow_or_candle false, both stops are placed and the first break is taken.
      - Stop: stop_atr_fraction (10%) of the ATR(atr_days) of RTH sessions from the entry,
        or with stop_mode "range" the other side of the OR (Zarattini & Aziz 2023, QQQ).
      - Optional target at target_r times the risk; otherwise hold to the time exit.
      - One trade per day. Everything is closed at flat_hour:flat_minute.

    An entry is the first trade beyond the level (a stop-market order), filled at that
    trade's price. There is no confirmation step.

    The ATR is built from the tick stream, or from seed candles (aggregation_params with
    1-minute candles covering at least atr_days full sessions). Unseeded backtests need
    persist_across_files: true. Half days are left out of the ATR. A day is not traded if
    the date is in skip_dates, the session's open was not seen, or the ATR history is not
    full yet. A continuous symbol such as MNQ.v.0 hides its rolls, so list roll days in
    skip_dates; their true range is also taken as high - low, without the gap from the
    prior close.

    If the farmer starts mid-session, seed candles rebuild today's OR, and a breakout that
    already happened in them uses up the day.
    """

    def __init__(
        self,
        logger: logging.Logger,
        candles: List[Dict[str, Any]],
        params: OrbParams,
    ) -> None:
        self.logger = logger
        self.tz = ZoneInfo("America/Chicago")

        # Core
        self.tick_size = params.tick_size
        self.tick_value = params.tick_value
        self.precision = params.precision
        self.num_contracts = params.num_contracts

        # Signal
        if params.or_minutes < 1:
            raise ValueError("or_minutes must be at least 1")
        self.or_minutes = params.or_minutes
        self.follow_or_candle = params.follow_or_candle
        self.stop_mode = params.stop_mode
        self.stop_atr_fraction = params.stop_atr_fraction
        self.atr_days = params.atr_days
        self.target_r = params.target_r
        self.min_or_atr = params.min_or_atr
        self.max_or_atr = params.max_or_atr
        self.direction = params.direction

        # Sessions
        self.rth_start = time(params.rth_start_hour, params.rth_start_minute)
        self.rth_end = time(params.rth_end_hour, params.rth_end_minute)
        self.flat_time = time(params.flat_hour, params.flat_minute)

        # Data hygiene
        self.skip_dates = {d.replace("-", "") for d in params.skip_dates}
        self.min_session_minutes = params.min_session_minutes
        self.max_open_delay = params.max_open_delay_minutes

        # State
        self._true_ranges: Deque[float] = deque(maxlen=self.atr_days)
        self._prior: Optional[_Session] = None
        self._current: Optional[_Session] = None

        self._seed(candles)

    def _ct(self, t: datetime) -> str:
        return t.astimezone(self.tz).strftime("%Y-%m-%d %H:%M:%S CT")

    def _round(self, price: float) -> float:
        return round(round(price / self.tick_size) * self.tick_size, self.precision)

    def _minutes_since_open(self, local: datetime) -> float:
        start = local.replace(
            hour=self.rth_start.hour,
            minute=self.rth_start.minute,
            second=0,
            microsecond=0,
        )
        return (local - start).total_seconds() / 60

    def _in_rth(self, local: datetime) -> bool:
        return self.rth_start <= local.time() < self.rth_end

    def _skipped(self, day: date) -> bool:
        return day.strftime("%Y%m%d") in self.skip_dates

    def atr(self) -> Optional[float]:
        """Average RTH true range over the last atr_days full sessions; None until full."""
        if len(self._true_ranges) < self.atr_days:
            return None
        return sum(self._true_ranges) / len(self._true_ranges)

    # Sessions

    def _finalize(self, s: _Session) -> None:
        if s.open_valid and s.minutes >= self.min_session_minutes:
            tr = s.high - s.low
            prior = self._prior
            same_contract = (
                prior is not None
                and prior.symbol == s.symbol
                and not self._skipped(s.day)
            )
            if prior is not None and same_contract:
                tr = max(tr, abs(s.high - prior.close), abs(s.low - prior.close))
            self._true_ranges.append(tr)
        self._prior = s

    def _on_price(
        self,
        t: datetime,
        high: float,
        low: float,
        close: float,
        symbol: Optional[str],
        open_price: Optional[float] = None,
    ) -> Optional[_Session]:
        """Update the session; returns it if t is inside the RTH session."""
        local = t.astimezone(self.tz)
        if not self._in_rth(local):
            return None

        day = local.date()
        since_open = self._minutes_since_open(local)
        if self._current is None or self._current.day != day:
            if self._current is not None and self._current.day < day:
                self._finalize(self._current)
            first = open_price if open_price is not None else close
            self._current = _Session(
                day=day,
                symbol=symbol,
                open=first,
                open_valid=since_open <= self.max_open_delay,
                first_t=t,
                last_t=t,
                high=high,
                low=low,
                close=close,
                or_high=high,
                or_low=low,
                or_close=close,
            )

        s = self._current
        if since_open >= self.or_minutes and not s.or_complete:
            # The OR is final before this price is looked at as a breakout
            self._complete_or(s, t)

        s.last_t, s.close = t, close
        s.high, s.low = max(s.high, high), min(s.low, low)
        if not s.or_complete:
            s.or_high, s.or_low, s.or_close = (
                max(s.or_high, high),
                min(s.or_low, low),
                close,
            )
        return s

    def _skip_reason(self, s: _Session, atr: Optional[float]) -> Optional[str]:
        if self._skipped(s.day):
            return "date is in skip_dates"
        if not s.open_valid:
            return "the session's open was not seen"
        needs_atr = (
            self.stop_mode == "atr"
            or self.min_or_atr is not None
            or self.max_or_atr is not None
        )
        if needs_atr and atr is None:
            return f"ATR history has {len(self._true_ranges)}/{self.atr_days} sessions"
        or_range = s.or_high - s.or_low
        if atr is not None and self.min_or_atr is not None:
            if or_range < self.min_or_atr * atr:
                return f"OR {or_range:.2f} is below {self.min_or_atr} x ATR {atr:.2f}"
        if atr is not None and self.max_or_atr is not None:
            if or_range > self.max_or_atr * atr:
                return f"OR {or_range:.2f} is above {self.max_or_atr} x ATR {atr:.2f}"
        if self.follow_or_candle and s.or_close == s.open:
            return "the OR candle is a doji"
        return None

    def _complete_or(self, s: _Session, t: datetime) -> None:
        s.or_complete = True
        atr = self.atr()
        atr_str = f"{atr:.2f}" if atr is not None else "n/a"
        context = (
            f"OR open={s.open} high={s.or_high} low={s.or_low} close={s.or_close} "
            f"range={s.or_high - s.or_low:.2f} atr={atr_str}"
        )

        reason = self._skip_reason(s, atr)
        if reason is not None:
            self.logger.info(f"[{self._ct(t)}] ORB not trading: {reason} ({context})")
            return

        sides: List[Tuple[str, float]] = []
        if not self.follow_or_candle or s.or_close > s.open:
            sides.append(("LONG", s.or_high))
        if not self.follow_or_candle or s.or_close < s.open:
            sides.append(("SHORT", s.or_low))
        s.armed = [(d, lvl) for d, lvl in sides if self.direction in (None, d)]
        if self.stop_mode == "atr" and atr is not None:
            s.stop_distance = self.stop_atr_fraction * atr

        armed = ", ".join(
            f"{d} above {lvl}" if d == "LONG" else f"{d} below {lvl}"
            for d, lvl in s.armed
        )
        self.logger.info(f"[{self._ct(t)}] ORB armed: {armed or 'nothing'} ({context})")

    def _seed(self, candles: List[Dict[str, Any]]) -> None:
        for candle in candles:
            t = candle["t"]
            if isinstance(t, str):
                t = datetime.fromisoformat(t.replace("Z", "+00:00"))
            s = self._on_price(
                t,
                candle["h"],
                candle["l"],
                candle["c"],
                candle.get("symbol"),
                open_price=candle["o"],
            )
            # A breakout inside the seed candles has already happened: don't chase it
            if s is not None and s.or_complete and s.armed:
                if self._broken(s, candle["h"], candle["l"]) is not None:
                    self.logger.info(
                        f"ORB breakout already happened at {self._ct(t)}, not trading today"
                    )
                    s.armed = []
        if self._true_ranges or self._current is not None:
            self.logger.info(
                f"ORB seeded: {len(self._true_ranges)} sessions of ATR history, "
                f"prior={self._prior.day if self._prior else None}, "
                f"current={self._current.day if self._current else None}"
            )

    def _broken(
        self, s: _Session, high: float, low: float
    ) -> Optional[Tuple[str, float]]:
        for direction, level in s.armed:
            if direction == "LONG" and high > level:
                return direction, level
            if direction == "SHORT" and low < level:
                return direction, level
        return None

    def is_flat_time(self, t: datetime) -> bool:
        return t.astimezone(self.tz).time() >= self.flat_time

    def check(self, tick: Tick, **kwargs: Any) -> Signal | None:
        """
        Update the session on every tick and return a Signal on the day's first trade
        beyond an armed OR level.
        """
        s = self._on_price(tick.t, tick.price, tick.price, tick.price, tick.symbol)
        if s is None or not s.or_complete or not s.armed:
            return None
        if self.is_flat_time(tick.t):
            return None

        broken = self._broken(s, tick.price, tick.price)
        if broken is None:
            return None
        direction, level = broken
        s.armed = []

        entry = tick.price
        sign = 1 if direction == "LONG" else -1
        if s.stop_distance is not None:
            stop_loss = self._round(entry - sign * s.stop_distance)
        else:
            stop_loss = s.or_low if direction == "LONG" else s.or_high
        take_profit = 0.0
        if self.target_r is not None:
            take_profit = self._round(
                entry + sign * self.target_r * abs(entry - stop_loss)
            )

        target_str = f" tp={take_profit}" if self.target_r is not None else ""
        self.logger.info(
            f"[{self._ct(tick.t)}] {direction} ORB at {entry} (level {level}, "
            f"OR [{s.or_low}, {s.or_high}]) sl={stop_loss}{target_str}"
        )
        return Signal(
            timestamp=tick.t,
            direction=direction,
            entry=entry,
            size=self.num_contracts,
            profit_target=take_profit,
            stop_target=stop_loss,
        )

    def get_backtest_handler(
        self,
    ) -> Callable[[Tick, logging.Logger, TickerState], None]:
        return orb_handler

    def get_live_handler(self) -> Callable[[Tick, logging.Logger, TickerState], None]:
        return orb_handler

    def __repr__(self) -> str:
        return (
            f"OpeningRangeBreakout(or={self.or_minutes}m, stop={self.stop_mode}, "
            f"follow_or_candle={self.follow_or_candle}, target_r={self.target_r})"
        )


def _exit(
    state: TickerState,
    logger: logging.Logger,
    strategy: OpeningRangeBreakout,
    tick: Tick,
    price: float,
    reason: str,
) -> None:
    position = state.position
    if position is None:
        return

    pnl = position.close(price)
    state.total_pnl += pnl

    log_with_color(
        logger,
        f"[{strategy._ct(tick.t)}] ORB {reason}, "
        f"Start = {strategy._ct(position.timestamp)}, End = {strategy._ct(tick.t)}, "
        f"PnL = ${pnl:.2f}",
        Fore.GREEN if pnl > 0 else Fore.RED,
        "info",
    )
    state.position = None


def orb_handler(tick: Tick, logger: logging.Logger, state: TickerState) -> None:
    if type(state.strategy) != OpeningRangeBreakout:
        raise ValueError(
            f"Expected OpeningRangeBreakout strategy in state, got {type(state.strategy)}"
        )

    strategy = state.strategy
    signal = strategy.check(tick)
    position = state.position

    if position is not None:
        long = position.direction == "LONG"
        if strategy.is_flat_time(tick.t):
            _exit(state, logger, strategy, tick, tick.price, "time exit")
        elif (long and tick.price <= position.stop_loss) or (
            not long and tick.price >= position.stop_loss
        ):
            _exit(state, logger, strategy, tick, position.stop_loss, "stop loss")
        elif position.take_profit != 0.0 and (
            (long and tick.price >= position.take_profit)
            or (not long and tick.price <= position.take_profit)
        ):
            _exit(state, logger, strategy, tick, position.take_profit, "take profit")
        return

    if signal is not None:
        state.position = Position(
            timestamp=signal.timestamp,
            direction=signal.direction,
            entries=[Entry(price=signal.entry, size=signal.size)],
            tick_size=strategy.tick_size,
            tick_value=strategy.tick_value,
            take_profit=signal.profit_target,
            stop_loss=signal.stop_target,
            order_manager=state.order_manager,
        )
