import logging
from datetime import datetime, timedelta, timezone
from typing import List

import pytest

from core.types import Tick
from farm.stale import SkipTicksBefore
from tickers import TickerState

START = datetime(2026, 12, 21, 22, 2, 18, tzinfo=timezone.utc)  # 16:02:18 CT


def tick(t: datetime, price: float = 7416.25) -> Tick:
    return Tick(t=t, price=price, size=1, side="B", symbol="MESH7")


def test_drops_ticks_from_before_start_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: List[Tick] = []
    handler = SkipTicksBefore(lambda tk, lg, st: seen.append(tk), cutoff=START)
    logger = logging.getLogger("stale_test")
    state = TickerState(strategy=None)  # type: ignore[arg-type]

    stale = START - timedelta(minutes=2, seconds=20)  # The 15:59:58 CT break trade
    reopen = START + timedelta(minutes=58)
    with caplog.at_level(logging.INFO, logger="stale_test"):
        handler(tick(stale), logger, state)
        handler(tick(stale), logger, state)
        handler(tick(START - timedelta(seconds=3)), logger, state)  # Within tolerance
        handler(tick(reopen, 7420.0), logger, state)

    assert [t.t for t in seen] == [START - timedelta(seconds=3), reopen]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "dropped 2 tick(s)" in caplog.text
