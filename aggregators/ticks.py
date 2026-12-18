import logging
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from api.models import AggregationParams, CsvDataSource, QuestDbDataSource
from core import Aggregator, Tick
from strategies import Dummy
from tickers import ContractRoll, CsvTicker, QuestDbTicker, TickerState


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
    Builds OHLCV candles by replaying the historical trades of
    params.data_source for each day in [start_date, end_date] through a
    ticker. The bucket timestamp is the floor of the tick time to the nearest
    candle length. Subclasses list the days that have data and build the
    ticker for one day.

    The active contract carries from one day to the next. Pass a ContractRoll
    to share it with a backtest run, so it also carries into the run's own
    ticks; without one, the replay starts on roll.start_symbol.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: AggregationParams,
        start_date: date,
        end_date: date,
        roll: Optional[ContractRoll] = None,
    ) -> None:
        data_source = params.data_source
        if not isinstance(data_source, (CsvDataSource, QuestDbDataSource)):
            raise ValueError(
                f"{type(self).__name__} replays trades, not data_source {data_source.kind}"
            )

        self.logger = logger
        self.params = params
        self.start_date = start_date
        self.end_date = end_date
        self.roll = roll if roll is not None else ContractRoll(logger, data_source)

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

        dates = self._dates()
        for d in dates:
            self._ticker(state, d.strftime("%Y%m%d")).start()

        if not dates:
            raise RuntimeError(
                f"No candles produced: no days with data from {self.start_date} "
                f"to {self.end_date}"
            )
        if not buckets:
            raise RuntimeError(
                f"No candles produced. current_symbol={self.roll.current_symbol} "
                f"symbols={self.roll.symbols} vols={self.roll.symbol_volumes}"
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
