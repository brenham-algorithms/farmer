from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Dict, Protocol

if TYPE_CHECKING:
    from api.models import AggregationParams
    from tickers.state import TickerState

    from .types import Signal, Tick


# Interface for anything that feeds ticks to a handler. A ticker takes the handler
# and its TickerState in the constructor, and start() calls
# handler(tick, logger, state) for every tick. start() blocks until the ticks run
# out (CSV) or the user stops it (live). Tickers subclass this explicitly.
class Ticker(Protocol):
    handler: Callable[[Tick, logging.Logger, TickerState], None]
    state: TickerState

    def start(self) -> None: ...


# Interface for anything that builds historical OHLCV candles to seed a strategy.
# An aggregator takes its AggregationParams (data source, lookback_days,
# candle_length) in the constructor, and get_candles() fetches or builds the
# candles, oldest first. Aggregators subclass this explicitly.
class Aggregator(Protocol):
    params: AggregationParams

    def get_candles(self) -> list[Dict[str, Any]]: ...


# Pseudo interface for anything that can implement a trading strategy
class Strategy(Protocol):
    def check(self, tick: Tick, **kwargs: Any) -> Signal | None: ...
    def get_backtest_handler(
        self,
    ) -> Callable[[Tick, logging.Logger, TickerState], None]: ...
    def get_live_handler(
        self,
    ) -> Callable[[Tick, logging.Logger, TickerState], None]: ...
