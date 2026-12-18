import logging
from datetime import date, datetime
from typing import Any, Dict, List

from api.models import AggregationParams, TickerParams
from core import Aggregator, Tick
from strategies import Dummy
from tickers import CsvTicker, QuestDbTicker, TickerState


# Helper that floors to the nearest 5-minute mark and returns a datetime object
def _floor_min(dt: datetime, minute_interval: int = 5) -> datetime:
    m = dt.minute - (dt.minute % minute_interval)
    return dt.replace(minute=m, second=0, microsecond=0)


def _aggregator_handler(tick: Tick, logger: logging.Logger, state: TickerState) -> None:
    """
    Aggregation handler that builds OHLCV candles in-memory as it streams ticks.
    The bucket timestamp is the floor of the tick time to the nearest candle length.
    """
    bkt = _floor_min(tick.t, state.candle_length), tick.symbol
    rec = state.buckets.get(bkt)
    if rec is None:
        # open=first price, high/low init to price, close updates, volume sums
        state.buckets[bkt] = {
            "o": tick.price,
            "h": tick.price,
            "l": tick.price,
            "c": tick.price,
            "v": tick.size,
        }
    else:
        if tick.price > rec["h"]:
            rec["h"] = tick.price
        if tick.price < rec["l"]:
            rec["l"] = tick.price
        rec["c"] = tick.price
        rec["v"] += tick.size


class TickAggregator(Aggregator):
    """
    Builds OHLCV candles by replaying historical trade ticks for each day in
    [start_date, end_date] through a ticker, carrying the active contract
    from one day to the next. The bucket timestamp is the floor of the tick
    time to the nearest candle length. Subclasses list the days that have
    data and build the ticker for one day.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: AggregationParams,
        ticker_params: TickerParams,
        start_date: date,
        end_date: date,
    ) -> None:
        self.logger = logger
        self.params = params
        self.ticker_params = ticker_params
        self.start_date = start_date
        self.end_date = end_date

        self.candles: List[Dict[str, Any]] = []

    def _dates(self) -> List[date]:
        raise NotImplementedError

    def _ticker(self, state: TickerState, trade_date: str) -> CsvTicker | QuestDbTicker:
        raise NotImplementedError

    def get_candles(self) -> List[Dict[str, Any]]:
        self._poll()

        return self.candles

    def _poll(self) -> None:
        # OHLCV state accumulator keyed by (bucket_ts, symbol)
        buckets: Dict[tuple[datetime, str], Dict[str, float]] = {}

        state: TickerState = TickerState(
            Dummy(),
            buckets=buckets,
            candle_length=self.params.candle_length,
        )

        ticker: CsvTicker | QuestDbTicker | None = None
        for d in self._dates():
            ticker = self._ticker(state, d.strftime("%Y%m%d"))
            ticker.start()

            # Carry forward the leader contract to the next day
            self.ticker_params.start_symbol = ticker.current_symbol

        if ticker is None:
            raise RuntimeError(
                f"No candles produced: no days with data from {self.start_date} "
                f"to {self.end_date}"
            )
        if not buckets:
            raise RuntimeError(
                f"No candles produced. current_symbol={ticker.current_symbol} "
                f"symbols={self.ticker_params.symbols} vols={ticker.symbol_volumes}"
            )

        # Flatten to list of dicts, sorted by time then symbol
        out: List[Dict[str, Any]] = []
        for (bkt_ts, sym), rec in sorted(
            buckets.items(), key=lambda x: (x[0][0], x[0][1])
        ):
            out.append(
                {
                    "t": bkt_ts.isoformat().replace("+00:00", "Z"),
                    "symbol": sym,
                    "o": round(rec["o"], 3),
                    "h": round(rec["h"], 3),
                    "l": round(rec["l"], 3),
                    "c": round(rec["c"], 3),
                    "v": int(rec["v"]),
                }
            )

        self.candles = out
