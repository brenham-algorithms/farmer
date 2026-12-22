import json
import logging
import os
import statistics
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from colorama import Fore

from api.models import DailyReversalParams
from config import log_with_color
from core.types import Entry, Position, Signal, Tick
from tickers import TickerState

# Days need at least this many same-source bars before the volume filter applies
_MIN_VOLUME_HISTORY = 5


@dataclass
class DailyBar:
    day: date  # UTC date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    source: str = "live"  # Volume medians only compare bars from the same source

    def shifted(self, offset: float) -> "DailyBar":
        return replace(
            self,
            open=self.open + offset,
            high=self.high + offset,
            low=self.low + offset,
            close=self.close + offset,
        )

    def to_json(self) -> Dict[str, Any]:
        out = asdict(self)
        out["day"] = self.day.isoformat()
        return out

    @staticmethod
    def from_json(d: Dict[str, Any]) -> "DailyBar":
        return DailyBar(**{**d, "day": date.fromisoformat(d["day"])})


@dataclass
class _Pending:
    target: int  # 1 long, -1 short, 0 flat
    atr: Optional[float]  # For the stop of a new position


@dataclass
class _Resume:
    """The position the replayed rules hold, to re-enter after a restart."""

    direction: int  # 1 long, -1 short
    stop: float
    entry: float  # The replayed fill: the open of the day it was entered
    opened: date  # That day (UTC)


class DailyReversal:
    """
    Daily mean reversion on equity index futures, held for days. Two published rules:

      ibs  (Pagonidis 2014): IBS = (close - low) / (high - low) of the day. Long below
           ibs_long_below, short above ibs_short_above (long_short). Re-decided at every
           close: stay in while the signal repeats, otherwise exit (or reverse).
      rsi2 (Connors & Alvarez 2008): long when close > SMA(trend_sma) and RSI(2) <
           rsi_long_below; exit when close > SMA(exit_sma). Shorts mirror it (long_short).

    Bars are UTC days, as in the research (Databento ohlcv-1d, 2010-2026). Weekend dates and
    thin days (volume below min_volume_ratio x the median, i.e. holidays) are left out. The
    decision is made when a bar completes and filled at the first trade of the next weekday
    UTC date, so a Friday decision fills at Monday 00:00 UTC, not at the Sunday open. A
    protective stop at stop_atr_multiple x ATR(atr_days) from the entry is checked on every
    tick; a day with a stop makes no decision at its close.

    History: completed bars are saved to history_file and reloaded on start. The seed
    candles (1-hour, aggregation_params) fill in the days since. If the contract changed
    (a roll), the stored bars are shifted by the price difference on the latest day both
    have, i.e. back-adjusted. The last seed day is treated as in progress.

    With resume_on_start, the rules are replayed over the history on start and the position
    they hold is entered at the first weekday tick, unless price is already beyond its stop.
    With no order manager (paper) it keeps the replayed entry price and date, so its PnL is
    the same as if the farmer had never stopped, and it is marked resumed (the journal
    writes a resume event, not a new fill). With an order manager the farmer flattened the
    real position on shutdown, so it is a real new entry at the current price.
    """

    def __init__(
        self,
        logger: logging.Logger,
        candles: List[Dict[str, Any]],
        params: DailyReversalParams,
    ) -> None:
        self.logger = logger

        # Core
        self.tick_size = params.tick_size
        self.tick_value = params.tick_value
        self.precision = params.precision
        self.num_contracts = params.num_contracts

        # Rules
        self.rule = params.rule
        self.long_short = params.long_short
        self.ibs_long_below = params.ibs_long_below
        self.ibs_short_above = params.ibs_short_above
        self.rsi_long_below = params.rsi_long_below
        self.rsi_short_above = params.rsi_short_above
        self.trend_sma = params.trend_sma
        self.exit_sma = params.exit_sma
        self.stop_atr_multiple = params.stop_atr_multiple
        self.atr_days = params.atr_days

        # Bars
        self.min_volume_ratio = params.min_volume_ratio
        self.volume_lookback = params.volume_lookback
        self.history_file = params.history_file
        self.max_history_bars = params.max_history_bars

        # State
        self.bars: List[DailyBar] = []  # Completed, valid bars
        self._current: Optional[DailyBar] = None  # The bar in progress
        self.pending: Optional[_Pending] = None
        self._stopped_on: Optional[date] = None
        self.resume: Optional[_Resume] = None

        self._seed(candles)
        if params.resume_on_start:
            self.resume, self.pending = self._replay()
            self._log_resume()

    def _log_resume(self) -> None:
        """Say what the first weekday tick will do: the replayed position, then the
        decision from the last close, which overrides it."""
        name = {1: "LONG", -1: "SHORT", 0: "flat"}
        rule = self.rule.upper()
        held = 0 if self.resume is None else self.resume.direction
        pending = self.pending
        if pending is None or pending.target == held:
            if self.resume is not None:
                r = self.resume
                self.logger.info(
                    f"DAILY {rule} resuming {name[r.direction]} (entered {r.opened} at "
                    f"{r.entry}, stop {r.stop}) at the first weekday tick, unless price "
                    "is already beyond the stop"
                )
            else:
                self.logger.info(f"DAILY {rule} flat, nothing pending")
            return
        if self.resume is not None:
            r = self.resume
            was = (
                f"replayed position {name[r.direction]} (stop {r.stop}) is overridden: "
            )
        else:
            was = ""
        if pending.target == 0:
            self.logger.info(
                f"DAILY {rule} {was}the last close decided exit, so it stays flat"
            )
        else:
            self.logger.info(
                f"DAILY {rule} {was}the last close decided {name[pending.target]}, "
                "entered at the first weekday tick"
            )

    def _round(self, price: float) -> float:
        return round(round(price / self.tick_size) * self.tick_size, self.precision)

    # Indicators, all on completed bars (the last one is the decision bar)

    def atr(self, bars: List[DailyBar]) -> Optional[float]:
        n = self.atr_days
        if len(bars) < n:
            return None
        trs = []
        for i in range(len(bars) - n, len(bars)):
            b = bars[i]
            tr = b.high - b.low
            if i > 0:
                pc = bars[i - 1].close
                tr = max(tr, abs(b.high - pc), abs(b.low - pc))
            trs.append(tr)
        return sum(trs) / n

    @staticmethod
    def sma(bars: List[DailyBar], n: int) -> Optional[float]:
        if len(bars) < n:
            return None
        return sum(b.close for b in bars[-n:]) / n

    @staticmethod
    def rsi2(bars: List[DailyBar]) -> Optional[float]:
        """RSI(2) with Wilder-style smoothing (EWM alpha 1/2), over the last 100 bars."""
        closes = [b.close for b in bars[-101:]]
        if len(closes) < 3:
            return None
        up = dn = None
        for prev, cur in zip(closes, closes[1:]):
            d = cur - prev
            u, w = max(d, 0.0), max(-d, 0.0)
            up = u if up is None else 0.5 * up + 0.5 * u
            dn = w if dn is None else 0.5 * dn + 0.5 * w
        if not dn:
            return None
        assert up is not None
        return 100 - 100 / (1 + up / dn)

    @staticmethod
    def ibs(bar: DailyBar) -> Optional[float]:
        if bar.high == bar.low:
            return None
        return (bar.close - bar.low) / (bar.high - bar.low)

    def signal(self, bars: List[DailyBar]) -> int:
        """Entry signal at the close of the last bar: 1 long, -1 short, 0 none."""
        if not bars:
            return 0
        bar = bars[-1]
        if self.rule == "ibs":
            v = self.ibs(bar)
            if v is None:
                return 0
            if v < self.ibs_long_below:
                return 1
            if self.long_short and v > self.ibs_short_above:
                return -1
            return 0

        trend, rsi = self.sma(bars, self.trend_sma), self.rsi2(bars)
        if trend is None or rsi is None:
            return 0
        if bar.close > trend and rsi < self.rsi_long_below:
            return 1
        if self.long_short and bar.close < trend and rsi > self.rsi_short_above:
            return -1
        return 0

    def decide(
        self, bars: List[DailyBar], position: int, stopped: bool
    ) -> Optional[_Pending]:
        """The target at the close of the last bar; None leaves the position as it is."""
        if stopped:
            return None
        atr = self.atr(bars)
        s = self.signal(bars)
        if position == 0:
            return _Pending(s, atr) if s != 0 and atr is not None else None
        if self.rule == "ibs":
            return _Pending(s, atr) if s != position else None
        exit_sma = self.sma(bars, self.exit_sma)
        if exit_sma is None:
            return None
        close = bars[-1].close
        if (position > 0 and close > exit_sma) or (position < 0 and close < exit_sma):
            return _Pending(0, atr)
        return None

    def stop_for(self, direction: int, entry: float, atr: float) -> float:
        return self._round(entry - direction * self.stop_atr_multiple * atr)

    # Bars and history

    def _valid(self, bar: DailyBar, history: List[DailyBar]) -> bool:
        if bar.day.weekday() >= 5:
            return False
        same = [b.volume for b in history if b.source == bar.source]
        same = same[-(self.volume_lookback - 1) :] + [bar.volume]
        if len(same) < _MIN_VOLUME_HISTORY:
            return True
        return bar.volume >= self.min_volume_ratio * statistics.median(same)

    def _update(
        self,
        t: datetime,
        o: float,
        h: float,
        low: float,
        c: float,
        v: float,
    ) -> Optional[DailyBar]:
        """Add a price; returns the previous bar if this price started a new UTC day."""
        day = t.astimezone(timezone.utc).date()
        cur = self._current
        if cur is not None and cur.day == day:
            cur.high, cur.low, cur.close = max(cur.high, h), min(cur.low, low), c
            cur.volume += v
            return None
        self._current = DailyBar(day, o, h, low, c, v)
        if cur is not None and cur.day < day:
            return cur
        return None

    def _complete(self, bar: DailyBar) -> bool:
        """Close a bar; returns True if it is kept (a decision bar)."""
        if not self._valid(bar, self.bars):
            self.logger.info(f"DAILY bar {bar.day} left out (weekend or thin day)")
            return False
        self.bars.append(bar)
        del self.bars[: -self.max_history_bars]
        self._save()
        return True

    def _load(self) -> List[DailyBar]:
        if not self.history_file or not os.path.exists(self.history_file):
            return []
        with open(self.history_file) as f:
            return [DailyBar.from_json(b) for b in json.load(f)["bars"]]

    def _save(self) -> None:
        if not self.history_file:
            return
        try:
            os.makedirs(os.path.dirname(self.history_file) or ".", exist_ok=True)
            tmp = f"{self.history_file}.tmp"
            with open(tmp, "w") as f:
                json.dump({"bars": [b.to_json() for b in self.bars]}, f)
            os.replace(tmp, self.history_file)
        except OSError as e:
            self.logger.error(
                f"DAILY could not save history to {self.history_file}: {e}"
            )

    def _seed(self, candles: List[Dict[str, Any]]) -> None:
        # Candles -> UTC-day bars; the first day is partial (the window starts mid-day)
        # and the last is the bar in progress
        days: List[DailyBar] = []
        for candle in candles:
            t = candle["t"]
            if isinstance(t, str):
                t = datetime.fromisoformat(t.replace("Z", "+00:00"))
            day = t.astimezone(timezone.utc).date()
            if days and days[-1].day == day:
                b = days[-1]
                b.high, b.low = max(b.high, candle["h"]), min(b.low, candle["l"])
                b.close = candle["c"]
                b.volume += candle.get("v", 0)
            else:
                days.append(
                    DailyBar(
                        day,
                        candle["o"],
                        candle["h"],
                        candle["l"],
                        candle["c"],
                        candle.get("v", 0),
                    )
                )
        if days:
            self._current = days.pop()
        seeded: List[DailyBar] = []
        for b in days[1:]:
            if self._valid(b, seeded):
                seeded.append(b)

        stored = self._load()
        bars = seeded
        if stored and seeded:
            common = sorted(
                {b.day for b in stored} & {b.day for b in seeded}, reverse=True
            )
            if common:
                d = common[0]
                offset = next(b.close for b in seeded if b.day == d) - next(
                    b.close for b in stored if b.day == d
                )
                if abs(offset) >= self.tick_size:
                    self.logger.info(
                        f"DAILY history back-adjusted by {offset:+.2f} (close on {d})"
                    )
                stored = [b.shifted(offset) for b in stored]
                bars = stored + [b for b in seeded if b.day > stored[-1].day]
            else:
                self.logger.warning(
                    f"DAILY history ends {stored[-1].day}, before the seed candles: no "
                    "overlapping day to adjust it by, so it is not used"
                )
        elif stored:
            bars = stored
        self.bars = bars[-self.max_history_bars :]
        self._save()

        self.logger.info(
            f"DAILY {self.rule.upper()} seeded: {len(self.bars)} bars "
            f"({self.bars[0].day if self.bars else None} to "
            f"{self.bars[-1].day if self.bars else None}), "
            f"in progress {self._current.day if self._current else None}"
        )
        needed = self.trend_sma if self.rule == "rsi2" else self.atr_days
        if len(self.bars) < needed:
            self.logger.warning(
                f"DAILY {self.rule.upper()} needs {needed} bars, has {len(self.bars)}: "
                "no entries until then"
            )

    def _replay(self) -> Tuple[Optional[_Resume], Optional[_Pending]]:
        """Run the rules over the history; returns the position to resume and the pending decision."""
        pos, stop, entry, opened = 0, 0.0, 0.0, date.min
        pending: Optional[_Pending] = None
        bars = self.bars
        for i, bar in enumerate(bars + ([self._current] if self._current else [])):
            in_progress = i == len(bars)
            if in_progress and bar.day.weekday() >= 5:
                break  # The pending decision fills at the next weekday tick
            if pending is not None and pending.target != pos:
                pos = pending.target
                entry, opened = bar.open, bar.day
                if pos and pending.atr is not None:
                    stop = self.stop_for(pos, bar.open, pending.atr)
            pending = None
            stopped = bool(pos) and (
                (pos > 0 and bar.low <= stop) or (pos < 0 and bar.high >= stop)
            )
            if stopped:
                pos = 0
                if in_progress:
                    self._stopped_on = bar.day
            if not in_progress:
                pending = self.decide(bars[: i + 1], pos, stopped)
        resume = _Resume(pos, stop, entry, opened) if pos else None
        return resume, pending

    # Per tick

    def on_tick(self, tick: Tick, position: int) -> None:
        """Update the bars; when a bar completes, decide (sets pending)."""
        done = self._update(
            tick.t, tick.price, tick.price, tick.price, tick.price, tick.size
        )
        if done is None or not self._complete(done):
            return
        stopped = self._stopped_on == done.day
        self.pending = self.decide(self.bars, position, stopped)
        b = done
        ibs = self.ibs(b)
        rsi = self.rsi2(self.bars)
        atr = self.atr(self.bars)
        trend = self.sma(self.bars, self.trend_sma)
        self.logger.info(
            f"DAILY {self.rule.upper()} bar {b.day} O={b.open} H={b.high} L={b.low} "
            f"C={b.close} V={b.volume:.0f} ibs={'n/a' if ibs is None else f'{ibs:.2f}'} "
            f"rsi2={'n/a' if rsi is None else f'{rsi:.1f}'} "
            f"sma{self.trend_sma}={'n/a' if trend is None else f'{trend:.2f}'} "
            f"atr={'n/a' if atr is None else f'{atr:.2f}'} position={position} "
            f"decision={'hold' if self.pending is None else self.pending.target}"
        )

    def can_trade(self, tick: Tick) -> bool:
        return tick.t.astimezone(timezone.utc).weekday() < 5

    def mark_stopped(self, tick: Tick) -> None:
        self._stopped_on = tick.t.astimezone(timezone.utc).date()

    def check(self, tick: Tick, **kwargs: Any) -> Signal | None:
        # Signals come from on_tick and pending; the handler does the work
        return None

    def get_backtest_handler(
        self,
    ) -> Callable[[Tick, logging.Logger, TickerState], None]:
        return daily_reversal_handler

    def get_live_handler(self) -> Callable[[Tick, logging.Logger, TickerState], None]:
        return daily_reversal_handler

    def __repr__(self) -> str:
        return (
            f"DailyReversal(rule={self.rule}, long_short={self.long_short}, "
            f"bars={len(self.bars)})"
        )


def _direction(position: Optional[Position]) -> int:
    if position is None:
        return 0
    return 1 if position.direction == "LONG" else -1


def _exit(
    state: TickerState, logger: logging.Logger, tick: Tick, price: float, reason: str
) -> None:
    position = state.position
    if position is None:
        return
    pnl = position.close(price)
    state.total_pnl += pnl
    log_with_color(
        logger,
        f"DAILY {reason}, Start = {position.timestamp}, End = {tick.t}, "
        f"PnL = ${pnl:.2f}",
        Fore.GREEN if pnl > 0 else Fore.RED,
        "info",
    )
    state.position = None


def _enter(
    state: TickerState,
    logger: logging.Logger,
    strategy: DailyReversal,
    tick: Tick,
    direction: int,
    stop: float,
    resume: Optional[_Resume] = None,
) -> None:
    name = "LONG" if direction > 0 else "SHORT"
    rule = strategy.rule.upper()
    timestamp, price = tick.t, tick.price
    if resume is not None and state.order_manager is None:
        # Paper: carry on with the replayed position as if never stopped
        timestamp = datetime.combine(resume.opened, datetime.min.time(), timezone.utc)
        price = resume.entry
        logger.info(
            f"DAILY {rule} resumed {name} entered {resume.opened} at {price} sl={stop}"
        )
    else:
        logger.info(f"DAILY {rule} {name} at {price} sl={stop}")
    state.position = Position(
        timestamp=timestamp,
        direction=name,
        entries=[Entry(price=price, size=strategy.num_contracts)],
        tick_size=strategy.tick_size,
        tick_value=strategy.tick_value,
        stop_loss=stop,
        order_manager=state.order_manager,
        resumed=resume is not None and state.order_manager is None,
    )


def daily_reversal_handler(
    tick: Tick, logger: logging.Logger, state: TickerState
) -> None:
    if type(state.strategy) != DailyReversal:
        raise ValueError(
            f"Expected DailyReversal strategy in state, got {type(state.strategy)}"
        )
    strategy = state.strategy

    strategy.on_tick(tick, _direction(state.position))

    if strategy.can_trade(tick):
        # Fills happen at the first weekday tick: a position to resume after a restart,
        # then the decision from the last close (which can override it)
        current = _direction(state.position)
        target, stop = current, None
        resume, strategy.resume = strategy.resume, None
        resuming: Optional[_Resume] = None
        if resume is not None and state.position is None:
            beyond = (resume.direction > 0 and tick.price <= resume.stop) or (
                resume.direction < 0 and tick.price >= resume.stop
            )
            if not beyond:
                target, stop, resuming = resume.direction, resume.stop, resume
        pending, strategy.pending = strategy.pending, None
        if pending is not None and pending.target != target:
            target, stop, resuming = pending.target, None, None
            if target != 0 and pending.atr is not None:
                stop = strategy.stop_for(target, tick.price, pending.atr)

        if target != current:
            if state.position is not None:
                _exit(state, logger, tick, tick.price, "exit")
            if target != 0 and stop is not None:
                _enter(state, logger, strategy, tick, target, stop, resuming)

    position = state.position
    if position is not None:
        long = position.direction == "LONG"
        if (long and tick.price <= position.stop_loss) or (
            not long and tick.price >= position.stop_loss
        ):
            # Fill at the stop, or at the trade that gapped through it
            fill = (
                min(tick.price, position.stop_loss)
                if long
                else max(tick.price, position.stop_loss)
            )
            _exit(state, logger, tick, fill, "stop loss")
            strategy.mark_stopped(tick)
