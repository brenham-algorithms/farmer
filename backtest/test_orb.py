from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from api.models import OrbParams
from config import init_null_logger
from core.types import Tick
from strategies import OpeningRangeBreakout
from strategies.opening_range_breakout import orb_handler
from tickers import TickerState

# June: Chicago is UTC-5, so 13:30 UTC = 08:30 CT


def at(day: date, minutes_after_open: float) -> datetime:
    return datetime(
        day.year, day.month, day.day, 13, 30, tzinfo=timezone.utc
    ) + timedelta(minutes=minutes_after_open)


def tick(day: date, minute: float, price: float, symbol: str = "X") -> Tick:
    return Tick(t=at(day, minute), price=price, size=1, side="B", symbol=symbol)


HISTORY_DAYS = [date(2026, 6, 8), date(2026, 6, 9)]
TODAY = date(2026, 6, 10)


def history() -> List[Tick]:
    """Two full sessions, each 100 -> 110 -> 90 -> 100: true range 20, so ATR 20."""
    return [
        tick(d, m, p)
        for d in HISTORY_DAYS
        for m, p in ((0, 100.0), (60, 110.0), (120, 90.0), (389, 100.0))
    ]


def make_strategy(
    candles: List[Dict[str, Any]] = [], **overrides: Any
) -> OpeningRangeBreakout:
    params = OrbParams(
        **{"tick_size": 0.25, "tick_value": 0.50, "atr_days": 2, **overrides}
    )
    return OpeningRangeBreakout(init_null_logger("INFO"), candles, params)


def run(strategy: OpeningRangeBreakout, ticks: List[Tick]) -> TickerState:
    state = TickerState(strategy=strategy)
    for t in ticks:
        orb_handler(t, init_null_logger("INFO"), state)
    return state


def today(*moves: tuple) -> List[Tick]:
    return [tick(TODAY, m, p) for m, p in moves]


# Up OR candle: open 100, high 102, low 99, close 101
UP_OR = ((0, 100.0), (1, 102.0), (2, 99.0), (4, 101.0))
DOWN_OR = ((0, 100.0), (1, 102.0), (2, 99.0), (4, 99.5))


def test_atr_from_history() -> None:
    strategy = make_strategy()
    run(strategy, history() + today((0, 100.0)))
    assert strategy.atr() == pytest.approx(20.0)


def test_long_breakout_then_time_exit() -> None:
    strategy = make_strategy()
    # Long at 102.5 (first trade above the OR high), stop 10% x ATR 20 = 2 points below
    state = run(strategy, history() + today(*UP_OR, (10, 102.5), (60, 105.0)))
    assert state.position is not None
    assert state.position.stop_loss == pytest.approx(100.5)
    state = run_more(strategy, state, today((389, 106.0)))
    assert state.position is None
    assert state.total_pnl == pytest.approx(7.0)  # 3.5 points x $2


def run_more(
    strategy: OpeningRangeBreakout, state: TickerState, ticks: List[Tick]
) -> TickerState:
    for t in ticks:
        orb_handler(t, init_null_logger("INFO"), state)
    return state


def test_follows_the_or_candle() -> None:
    # Up candle: a break of the OR low is ignored, and the day only trades long
    strategy = make_strategy()
    state = run(strategy, history() + today(*UP_OR, (10, 98.0), (20, 102.5)))
    assert state.position is not None and state.position.direction == "LONG"

    # Down candle: only the OR low is armed
    strategy = make_strategy()
    state = run(strategy, history() + today(*DOWN_OR, (10, 103.0), (20, 98.75)))
    assert state.position is not None and state.position.direction == "SHORT"
    assert state.position.entries[0].price == 98.75
    assert state.position.stop_loss == pytest.approx(100.75)


def test_first_break_when_not_following_the_candle() -> None:
    strategy = make_strategy(follow_or_candle=False)
    state = run(strategy, history() + today(*UP_OR, (10, 98.0)))
    assert state.position is not None and state.position.direction == "SHORT"


def test_doji_is_not_traded() -> None:
    strategy = make_strategy()
    state = run(
        strategy, history() + today((0, 100.0), (1, 102.0), (4, 100.0), (10, 103.0))
    )
    assert state.position is None


def test_touching_the_level_is_not_a_break() -> None:
    strategy = make_strategy()
    state = run(strategy, history() + today(*UP_OR, (10, 102.0)))
    assert state.position is None


def test_one_trade_per_day() -> None:
    strategy = make_strategy()
    # Stopped out at 100.5, then a second break of the OR high is ignored
    state = run(
        strategy, history() + today(*UP_OR, (10, 102.5), (20, 100.0), (30, 103.0))
    )
    assert state.position is None
    assert state.total_pnl == pytest.approx(-4.0)  # stop fill at 100.5: -2 points x $2


def test_range_stop_and_target() -> None:
    strategy = make_strategy(stop_mode="range", target_r=2.0)
    # Long 102.5, stop at the OR low 99 (3.5 risk), target 102.5 + 7 = 109.5
    state = run(strategy, history() + today(*UP_OR, (10, 102.5)))
    assert state.position is not None
    assert (state.position.stop_loss, state.position.take_profit) == (99.0, 109.5)
    state = run_more(strategy, state, today((30, 110.0)))
    assert state.position is None
    assert state.total_pnl == pytest.approx(14.0)


def test_range_stop_needs_no_history() -> None:
    strategy = make_strategy(stop_mode="range")
    state = run(strategy, today(*UP_OR, (10, 102.5)))
    assert state.position is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"skip_dates": ["20260610"]},
        {"atr_days": 3},  # Only 2 sessions of history
        {"direction": "SHORT"},
        {"min_or_atr": 0.2},  # OR 3 < 0.2 x 20
        {"max_or_atr": 0.1},  # OR 3 > 0.1 x 20
    ],
)
def test_not_traded(overrides: Dict[str, Any]) -> None:
    strategy = make_strategy(**overrides)
    state = run(strategy, history() + today(*UP_OR, (10, 102.5)))
    assert state.position is None


def test_open_not_seen_skips_the_day() -> None:
    strategy = make_strategy()
    state = run(strategy, history() + today((3, 100.0), (4, 101.0), (10, 102.5)))
    assert state.position is None


def test_no_entry_after_flat_time() -> None:
    strategy = make_strategy()
    state = run(strategy, history() + today(*UP_OR, (389.5, 103.0)))
    assert state.position is None


def test_half_day_left_out_of_atr() -> None:
    strategy = make_strategy()
    half_day = date(2026, 6, 5)
    half = [
        tick(half_day, 0, 100.0),
        tick(half_day, 100, 150.0),
        tick(half_day, 200, 100.0),
    ]
    run(strategy, half + history() + today((0, 100.0)))
    assert strategy.atr() == pytest.approx(20.0)


def test_roll_day_true_range_ignores_the_gap() -> None:
    # The second day opens 50 points away on a new contract
    strategy = make_strategy(skip_dates=["20260609"])
    ticks = [
        tick(HISTORY_DAYS[0], 0, 100.0),
        tick(HISTORY_DAYS[0], 389, 100.0),
        tick(HISTORY_DAYS[1], 0, 150.0),
        tick(HISTORY_DAYS[1], 389, 160.0),
    ]
    run(strategy, ticks + today((0, 100.0)))
    assert strategy.atr() == pytest.approx(5.0)  # (0 + 10) / 2


def candle(
    day: date, minute: int, o: float, h: float, l: float, c: float
) -> Dict[str, Any]:
    return {"t": at(day, minute).isoformat(), "o": o, "h": h, "l": l, "c": c, "v": 10}


def history_candles() -> List[Dict[str, Any]]:
    return [
        candle(d, m, 100.0, h, l, c)
        for d in HISTORY_DAYS
        for m, h, l, c in (
            (0, 100.0, 100.0, 100.0),
            (60, 110.0, 90.0, 100.0),
            (389, 100.0, 100.0, 100.0),
        )
    ]


def test_seeded_from_candles_mid_session() -> None:
    # Started at 08:40: the seed has today's OR (up candle) and no breakout yet
    seed = history_candles() + [
        candle(TODAY, 0, 100.0, 102.0, 99.0, 101.0),
        candle(TODAY, 5, 101.0, 101.5, 100.5, 101.0),
    ]
    strategy = make_strategy(candles=seed)
    assert strategy.atr() == pytest.approx(20.0)
    state = run(strategy, today((10, 102.5)))
    assert state.position is not None and state.position.direction == "LONG"


def test_breakout_inside_the_seed_is_not_chased() -> None:
    seed = history_candles() + [
        candle(TODAY, 0, 100.0, 102.0, 99.0, 101.0),
        candle(TODAY, 5, 101.0, 103.0, 100.5, 102.0),
    ]
    strategy = make_strategy(candles=seed)
    state = run(strategy, today((10, 104.0)))
    assert state.position is None
