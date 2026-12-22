import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from api.models import DailyReversalParams
from config import init_null_logger
from core.types import Tick
from strategies import DailyReversal
from strategies.daily_reversal import DailyBar, _Resume, daily_reversal_handler
from tickers import TickerState

# 2026-06-01 is a Monday
MONDAY = date(2026, 6, 1)


def weekdays(n: int, start: date = MONDAY) -> List[date]:
    out: List[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def at(d: date, hour: float) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(hours=hour)


def tick(d: date, hour: float, price: float, size: int = 10) -> Tick:
    return Tick(t=at(d, hour), price=price, size=size, side="B", symbol="X")


def bar_ticks(d: date, o: float, h: float, low: float, c: float) -> List[Tick]:
    return [tick(d, 1, o), tick(d, 6, h), tick(d, 12, low), tick(d, 20, c)]


def flat_history(days: List[date]) -> List[Tick]:
    """Bars with range 10 and IBS 0.5: no signals, ATR 10."""
    return [t for d in days for t in bar_ticks(d, 100, 105, 95, 100)]


def make(candles: List[Dict[str, Any]] = [], **overrides: Any) -> DailyReversal:
    params = DailyReversalParams(
        **{
            "tick_size": 0.25,
            "tick_value": 1.25,
            "rule": "ibs",
            "atr_days": 3,
            **overrides,
        }
    )
    return DailyReversal(init_null_logger("INFO"), candles, params)


def run(
    strategy: DailyReversal, ticks: List[Tick], state: TickerState | None = None
) -> TickerState:
    state = state or TickerState(strategy=strategy)
    for t in ticks:
        daily_reversal_handler(t, init_null_logger("INFO"), state)
    return state


def test_bars_are_utc_days_and_weekends_are_left_out() -> None:
    strategy = make()
    days = weekdays(6)  # Mon-Fri, then the next Monday
    sunday = days[4] + timedelta(days=2)
    run(
        strategy,
        flat_history(days[:5])
        + bar_ticks(sunday, 100, 101, 99, 100)
        + flat_history(days[5:]),
    )
    assert [b.day for b in strategy.bars] == days[:5]  # Monday is still in progress


def test_ibs_long_fills_at_the_next_weekday_open_and_exits_next_close() -> None:
    strategy = make()
    days = weekdays(6)
    ticks = flat_history(days[:4])
    ticks += bar_ticks(days[4], 100, 105, 95, 96)  # Friday closes near its low: IBS 0.1
    ticks += [tick(days[4] + timedelta(days=2), 22, 97)]  # Sunday evening: no fill yet
    state = run(strategy, ticks)
    assert state.position is None
    state = run(strategy, [tick(days[5], 0.01, 98)], state)  # Monday 00:00 UTC
    assert state.position is not None and state.position.direction == "LONG"
    assert state.position.stop_loss == 68.0  # 98 - 3 x ATR 10
    # Monday closes mid-range (no signal), so the long exits at Tuesday's first trade
    state = run(
        strategy,
        bar_ticks(days[5], 98, 104, 97, 100)[1:]
        + [tick(MONDAY + timedelta(days=8), 0.01, 101)],
        state,
    )
    assert state.position is None
    assert state.total_pnl == pytest.approx(3 * 5)  # 3 points x $5


def test_short_only_when_long_short() -> None:
    days = weekdays(5)
    ticks = (
        flat_history(days[:3])
        + bar_ticks(days[3], 100, 105, 95, 104.5)
        + [tick(days[4], 0.01, 104)]
    )
    state = run(make(), ticks)
    assert state.position is not None and state.position.direction == "SHORT"
    state = run(make(long_short=False), ticks)
    assert state.position is None


def test_stop_and_no_decision_on_a_stopped_day() -> None:
    strategy = make()
    days = weekdays(6)
    ticks = flat_history(days[:3]) + bar_ticks(days[3], 100, 105, 95, 96)
    ticks += [tick(days[4], 0.01, 96), tick(days[4], 5, 60)]  # Gaps through the 66 stop
    ticks += [tick(days[4], 23, 61), tick(days[5], 0.01, 62)]  # Closes near its low
    state = run(strategy, ticks)
    assert state.position is None  # No re-entry from the stopped day's close
    assert state.total_pnl == pytest.approx(
        (60 - 96) * 5
    )  # Filled at the gap, not the stop


def test_thin_day_is_left_out() -> None:
    strategy = make()
    days = weekdays(8)
    ticks = flat_history(days[:6])
    ticks += [
        tick(days[6], h, 100, size=1) for h in (1, 6, 12, 20)
    ]  # A tenth of the volume
    ticks += flat_history(days[7:])
    run(strategy, ticks)
    assert days[6] not in [b.day for b in strategy.bars]


def closes_to_ticks(days: List[date], closes: List[float]) -> List[Tick]:
    out: List[Tick] = []
    prev = closes[0]
    for d, c in zip(days, closes):
        out += bar_ticks(d, prev, max(prev, c) + 1, min(prev, c) - 1, c)
        prev = c
    return out


def test_rsi2_long_above_the_trend_after_a_pullback() -> None:
    # 20 rising days (+2 each), then three drops of 5: RSI(2) about 5, close above SMA(23)
    closes = [100.0 + 2 * i for i in range(20)] + [133.0, 128.0, 123.0]
    days = weekdays(len(closes) + 1)
    ticks = closes_to_ticks(days, closes) + [tick(days[-1], 0.01, 123)]
    state = run(make(rule="rsi2", trend_sma=23), ticks)
    assert state.position is not None and state.position.direction == "LONG"

    # Without enough history for the trend average, nothing happens
    state = run(make(rule="rsi2", trend_sma=30), ticks)
    assert state.position is None


def candle(
    d: date, hour: int, o: float, h: float, low: float, c: float, v: float = 10
) -> Dict[str, Any]:
    return {"t": at(d, hour).isoformat(), "o": o, "h": h, "l": low, "c": c, "v": v}


def seed_candles(days: List[date], offset: float = 0.0) -> List[Dict[str, Any]]:
    return [
        candle(d, hour, 100 + offset, 105 + offset, 95 + offset, 100 + offset)
        for d in days
        for hour in (1, 12)
    ]


def test_seed_drops_the_partial_first_day_and_keeps_the_last_in_progress() -> None:
    days = weekdays(6)
    strategy = make(candles=seed_candles(days))
    assert [b.day for b in strategy.bars] == days[1:5]
    run(strategy, [tick(days[5], 20, 100), tick(days[5] + timedelta(days=3), 1, 100)])
    assert strategy.bars[-1].day == days[5]


def write_history(path: Path, bars: List[Tuple[date, float]]) -> None:
    path.write_text(
        json.dumps(
            {
                "bars": [
                    DailyBar(d, c, c + 5, c - 5, c, 1e6, "databento").to_json()
                    for d, c in bars
                ]
            }
        )
    )


def test_history_is_back_adjusted_to_the_new_contract(tmp_path: Path) -> None:
    path = tmp_path / "state" / "history.json"
    path.parent.mkdir()
    old = weekdays(10)
    write_history(path, [(d, 100.0) for d in old])
    # The new contract trades 20 points higher; its candles overlap the last 3 stored days
    strategy = make(
        candles=seed_candles(
            old[6:] + weekdays(3, old[-1] + timedelta(days=1)), offset=20
        ),
        history_file=str(path),
    )
    assert [b.day for b in strategy.bars[:10]] == old
    assert all(b.close == 120 for b in strategy.bars)
    assert len(strategy.bars) == 12  # 10 stored + 2 new complete days
    saved = json.loads(path.read_text())["bars"]
    assert len(saved) == 12 and saved[0]["close"] == 120


def test_history_without_overlap_is_not_used(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    write_history(path, [(d, 100.0) for d in weekdays(5)])
    later = weekdays(5, MONDAY + timedelta(days=28))
    strategy = make(candles=seed_candles(later), history_file=str(path))
    assert [b.day for b in strategy.bars] == later[1:4]


def test_history_grows_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    days = weekdays(5)
    run(make(history_file=str(path)), flat_history(days))
    reloaded = make(history_file=str(path))
    assert [b.day for b in reloaded.bars] == days[:4]


def test_resume_reenters_the_held_position(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    days = weekdays(7)
    # Day 4 closes near its low: the rules are long from day 5's open, and day 5 closes
    # near its low again, so they still hold it on day 6
    bars = [(d, 100.0) for d in days[:4]]
    write_history(path, bars)
    raw = json.loads(path.read_text())["bars"]
    raw.append(DailyBar(days[4], 100, 105, 95, 96, 1e6, "databento").to_json())
    raw.append(DailyBar(days[5], 96, 99, 94, 94.5, 1e6, "databento").to_json())
    path.write_text(json.dumps({"bars": raw}))

    strategy = make(history_file=str(path))
    # Long from day 5's open of 96, stop 96 - 3 x ATR 10
    assert strategy.resume == _Resume(1, 66.0, 96.0, days[5])
    state = run(strategy, [tick(days[6], 0.01, 95)])
    assert state.position is not None and state.position.direction == "LONG"
    assert state.position.stop_loss == 66.0
    # Paper: the replayed entry, not the restart tick's price
    assert state.position.resumed
    assert state.position.entries[0].price == 96.0
    assert state.position.timestamp.date() == days[5]

    # Already through the stop at restart: not re-entered
    state = run(make(history_file=str(path)), [tick(days[6], 0.01, 60)])
    assert state.position is None


class _FakeOrderManager:
    def __init__(self) -> None:
        self.entered: List[Tuple[str, int]] = []

    def enter_position(self, direction: str, size: int, **kwargs: Any) -> None:
        self.entered.append((direction, size))


def test_resume_with_an_order_manager_is_a_real_entry_at_the_tick(
    tmp_path: Path,
) -> None:
    path = tmp_path / "history.json"
    days = weekdays(7)
    write_history(path, [(d, 100.0) for d in days[:4]])
    raw = json.loads(path.read_text())["bars"]
    raw.append(DailyBar(days[4], 100, 105, 95, 96, 1e6, "databento").to_json())
    raw.append(DailyBar(days[5], 96, 99, 94, 94.5, 1e6, "databento").to_json())
    path.write_text(json.dumps({"bars": raw}))

    om = _FakeOrderManager()
    strategy = make(history_file=str(path))
    state = TickerState(strategy=strategy, order_manager=om)  # type: ignore[arg-type]
    run(strategy, [tick(days[6], 0.01, 95)], state)
    assert state.position is not None and not state.position.resumed
    assert state.position.entries[0].price == 95
    assert om.entered == [("LONG", 1)]


def test_decision_pending_at_restart_fills_at_the_next_tick(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    days = weekdays(6)
    write_history(path, [(d, 100.0) for d in days[:4]])
    raw = json.loads(path.read_text())["bars"]
    raw.append(DailyBar(days[4], 100, 105, 95, 96, 1e6, "databento").to_json())
    path.write_text(json.dumps({"bars": raw}))
    strategy = make(history_file=str(path))
    assert (
        strategy.resume is None and strategy.pending is not None
    )  # Fills at the next open
    state = run(strategy, [tick(days[5], 0.01, 50)])
    # Fills at the current price with a stop from there
    assert state.position is not None and state.position.stop_loss == 20.0


def test_resume_overridden_by_the_last_close_stays_flat_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "history.json"
    days = weekdays(7)
    # Long from day 5's open; day 5 closes mid-range, so the rules exit at day 6's open
    write_history(path, [(d, 100.0) for d in days[:4]])
    raw = json.loads(path.read_text())["bars"]
    raw.append(DailyBar(days[4], 100, 105, 95, 96, 1e6, "databento").to_json())
    raw.append(DailyBar(days[5], 96, 101, 91, 96, 1e6, "databento").to_json())
    path.write_text(json.dumps({"bars": raw}))

    logger = logging.getLogger("test_daily_reversal")
    params = DailyReversalParams(
        tick_size=0.25,
        tick_value=1.25,
        rule="ibs",
        atr_days=3,
        history_file=str(path),
    )
    with caplog.at_level(logging.INFO, logger=logger.name):
        strategy = DailyReversal(logger, [], params)
    assert strategy.resume is not None and strategy.resume.direction == 1
    assert strategy.pending is not None and strategy.pending.target == 0
    assert "overridden" in caplog.text and "stays flat" in caplog.text
    assert "resuming" not in caplog.text

    state = run(strategy, [tick(days[6], 0.01, 95)])
    assert state.position is None
