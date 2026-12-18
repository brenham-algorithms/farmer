import logging
from datetime import date
from pathlib import Path
from typing import Callable, Optional

from almanac import TradeReader

from aggregators import CsvAggregator, QuestDbAggregator
from api.models import AggregationParams, CsvDataSource, QuestDbDataSource, TickerParams
from core import Aggregator, Tick
from tickers import (
    ContractRoll,
    CsvTicker,
    QuestDbTicker,
    TickerState,
    open_trade_reader,
)


class TradeData:
    """
    A backtest's historical trades, from the daily Databento CSV files or from
    QuestDB, as ticker_params.data_source says. The QuestDB connection is
    opened once and shared by every day's ticker and aggregator, so use this
    as a context manager.

    The run has one ContractRoll, shared by every day's ticker and by the
    aggregators that seed from the same data source, so the active contract
    carries from each day to the next.
    """

    def __init__(self, logger: logging.Logger, ticker_params: TickerParams) -> None:
        data_source = ticker_params.data_source
        if not isinstance(data_source, (CsvDataSource, QuestDbDataSource)):
            raise ValueError(
                f"Unsupported data_source for backtesting: {data_source.kind}"
            )

        self.logger = logger
        self.ticker_params = ticker_params
        self.data_source = data_source
        self.roll = ContractRoll(logger, data_source)
        self.reader: Optional[TradeReader] = None
        if isinstance(data_source, QuestDbDataSource):
            self.reader = open_trade_reader(data_source)

    def _csv_path(self, bt_date: str) -> Path:
        assert isinstance(self.data_source, CsvDataSource)
        return Path(f"{self.data_source.data_dir}/glbx-mdp3-{bt_date}.trades.csv")

    def has_day(self, bt_date: str) -> bool:
        # RTH-only data sets have no trades for Sundays or exchange holidays
        if self.reader is None:
            path = self._csv_path(bt_date)
            if not path.exists():
                self.logger.warning(f"No trades file for {bt_date} ({path}), skipping")
                return False
            return True

        assert isinstance(self.data_source, QuestDbDataSource)
        symbols, source = self.data_source.symbols, self.data_source.source
        if not self.reader.has_day(symbols, bt_date, source):
            self.logger.warning(
                f"No trades in QuestDB for {bt_date} ({source}, {symbols}), skipping"
            )
            return False
        return True

    def ticker(
        self,
        handler: Callable[[Tick, logging.Logger, TickerState], None],
        state: TickerState,
        bt_date: str,
    ) -> CsvTicker | QuestDbTicker:
        if self.reader is None:
            return CsvTicker(
                self.logger, self.ticker_params, handler, state, bt_date, self.roll
            )
        return QuestDbTicker(
            self.logger,
            self.ticker_params,
            handler,
            state,
            bt_date,
            self.reader,
            self.roll,
        )

    def aggregator(
        self, params: AggregationParams, start_date: date, end_date: date
    ) -> Aggregator:
        if params.data_source == self.data_source:
            # The run's own trades: share the connection and the active contract
            if self.reader is None:
                return CsvAggregator(
                    self.logger, params, start_date, end_date, self.roll
                )
            return QuestDbAggregator(
                self.logger, params, start_date, end_date, self.reader, self.roll
            )

        # Other historical trades start from their own roll.start_symbol
        kind = params.data_source.kind
        if kind == "csv":
            return CsvAggregator(self.logger, params, start_date, end_date)
        if kind == "questdb":
            return QuestDbAggregator(self.logger, params, start_date, end_date)
        raise ValueError(
            f"Unsupported aggregation data_source for backtesting: {kind} "
            "(seeding candles must come from historical trades)"
        )

    def label(self, bt_date: str) -> str:
        """Where a day's trades came from, for BacktestResult.trades_file."""
        if self.reader is None:
            return str(self._csv_path(bt_date))
        assert isinstance(self.data_source, QuestDbDataSource)
        return f"questdb:{self.data_source.table}/{self.data_source.source}/{bt_date}"

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def __enter__(self) -> "TradeData":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
