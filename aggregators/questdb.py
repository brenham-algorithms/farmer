import logging
from datetime import date, timedelta
from typing import List

from almanac import TradeReader

from api.models import AggregationParams, TickerParams
from tickers import QuestDbTicker, TickerState

from .ticks import TickAggregator, _aggregator_handler


class QuestDbAggregator(TickAggregator):
    """
    Builds OHLCV candles from trades stored in QuestDB via QuestDbTicker,
    the same way CsvAggregator does from the CSV files. Days with no trades
    produce no ticks, so every calendar day in the range is tried.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: AggregationParams,
        ticker_params: TickerParams,
        start_date: date,
        end_date: date,
        reader: TradeReader,
    ) -> None:
        if ticker_params.data_source.kind != "questdb":
            raise ValueError(
                f"Invalid data source for QuestDbAggregator: {ticker_params.data_source.kind}"
            )

        super().__init__(logger, params, ticker_params, start_date, end_date)
        self.reader = reader

    def _dates(self) -> List[date]:
        days = (self.end_date - self.start_date).days + 1
        return [self.start_date + timedelta(days=i) for i in range(max(days, 0))]

    def _ticker(self, state: TickerState, trade_date: str) -> QuestDbTicker:
        return QuestDbTicker(
            self.logger,
            self.ticker_params,
            _aggregator_handler,
            state,
            trade_date,
            self.reader,
        )
