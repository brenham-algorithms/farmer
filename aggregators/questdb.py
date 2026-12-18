import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from almanac import TradeReader

from api.models import AggregationParams, TickerParams
from tickers import ContractRoll, QuestDbTicker, TickerState, open_trade_reader

from .ticks import TickAggregator, _aggregator_handler


class QuestDbAggregator(TickAggregator):
    """
    Builds OHLCV candles from trades stored in QuestDB via QuestDbTicker,
    the same way CsvAggregator does from the CSV files. Days with no trades
    produce no ticks, so every calendar day in the range is tried.

    Pass a reader to share one QuestDB connection (backtests do). Without one,
    get_candles() opens a connection for the call and closes it after.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: AggregationParams,
        start_date: date,
        end_date: date,
        reader: Optional[TradeReader] = None,
        roll: Optional[ContractRoll] = None,
    ) -> None:
        super().__init__(logger, params, start_date, end_date, roll)
        data_source = params.data_source
        if data_source.kind != "questdb":
            raise ValueError(
                f"Invalid data source for QuestDbAggregator: {data_source.kind}"
            )

        self.data_source = data_source
        self.reader = reader

    def get_candles(self) -> List[Dict[str, Any]]:
        if self.reader is not None:
            return super().get_candles()

        with open_trade_reader(self.data_source) as reader:
            self.reader = reader
            try:
                return super().get_candles()
            finally:
                self.reader = None

    def _dates(self) -> List[date]:
        days = (self.end_date - self.start_date).days + 1
        return [self.start_date + timedelta(days=i) for i in range(max(days, 0))]

    def _ticker(self, state: TickerState, trade_date: str) -> QuestDbTicker:
        assert self.reader is not None
        return QuestDbTicker(
            self.logger,
            TickerParams(data_source=self.data_source),
            _aggregator_handler,
            state,
            trade_date,
            self.reader,
            self.roll,
        )
