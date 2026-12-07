from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from api.models import VwapMeanReversionLadderParams
from config import init_null_logger
from core.types import Tick
from strategies import VwapMeanReversionLadder

CHICAGO = ZoneInfo("America/Chicago")


def ct(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 6, 10, hour, minute, tzinfo=CHICAGO)


def make(**overrides: Any) -> VwapMeanReversionLadder:
    params = VwapMeanReversionLadderParams(
        **{"tick_size": 0.25, "tick_value": 0.50, "cooldown_seconds": 0, **overrides}
    )
    return VwapMeanReversionLadder(init_null_logger("INFO"), [], params)


def tick(t: datetime, price: float) -> Tick:
    return Tick(t=t, price=price, size=1, side="B", symbol="X")


ENTRY = {"vwap": 100.0, "std_dev": 1.0, "session_volume": 5000}


@pytest.mark.parametrize(
    "hour,minute,blocked",
    [
        (8, 29, False),
        (8, 30, True),
        (12, 0, True),
        (16, 59, True),
        (17, 0, False),  # Session reset: entries resume
        (22, 0, False),
        (3, 0, False),
    ],
)
def test_entries_blocked_from_cutoff_to_reset(
    hour: int, minute: int, blocked: bool
) -> None:
    strategy = make(entry_cutoff_hour=8, entry_cutoff_minute=30)
    assert strategy.entries_blocked(ct(hour, minute)) is blocked
    signal = strategy.check(tick(ct(hour, minute), 97.5), **ENTRY)
    assert (signal is None) is blocked


def test_cutoff_window_wraps_past_midnight() -> None:
    strategy = make(entry_cutoff_hour=20)
    assert strategy.entries_blocked(ct(23))
    assert strategy.entries_blocked(ct(8))
    assert not strategy.entries_blocked(ct(18))


def test_no_cutoff_by_default() -> None:
    strategy = make()
    assert strategy.check(tick(ct(12), 97.5), **ENTRY) is not None


def test_adds_after_cutoff() -> None:
    kwargs = {"vwap": 100.0, "std_dev": 1.0}
    allowed = make(entry_cutoff_hour=8, entry_cutoff_minute=30)
    assert allowed.check_add(tick(ct(12), 97.0), 1, "LONG", **kwargs) is not None
    blocked = make(entry_cutoff_hour=8, entry_cutoff_minute=30, adds_after_cutoff=False)
    assert blocked.check_add(tick(ct(12), 97.0), 1, "LONG", **kwargs) is None
    assert blocked.check_add(tick(ct(7), 97.0), 1, "LONG", **kwargs) is not None
