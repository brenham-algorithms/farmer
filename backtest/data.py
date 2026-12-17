import logging
from datetime import date
from pathlib import Path
from typing import Callable, Optional

from almanac import TradeReader

from aggregators import CsvAggregator, QuestDbAggregator
from aggregators.ticks import TickAggregator
from api.models import AggregationParams, TickerParams
from core import Tick
from tickers import CsvTicker, QuestDbTicker, TickerState, open_trade_reader


class TradeData:
    """
    A backtest's historical trades, from the daily Databento CSV files or from
    QuestDB, as ticker_params.data_source says. The QuestDB connection is
    opened once and shared by every day's ticker and aggregator, so use this
    as a context manager.
    """

    def __init__(self, logger: logging.Logger, ticker_params: TickerParams) -> None:
        self.logger = logger
        self.ticker_params = ticker_params

        data_source = ticker_params.data_source
        self.reader: Optional[TradeReader] = None
        if data_source.kind == "questdb":
            self.reader = open_trade_reader(data_source)
        elif data_source.kind != "csv":
            raise ValueError(
                f"Unsupported data_source for backtesting: {data_source.kind}"
            )

    def _csv_path(self, bt_date: str) -> Path:
        data_dir = getattr(self.ticker_params.data_source, "data_dir", "")
        return Path(f"{data_dir}/glbx-mdp3-{bt_date}.trades.csv")

    def has_day(self, bt_date: str) -> bool:
        # RTH-only data sets have no trades for Sundays or exchange holidays
        if self.reader is None:
            path = self._csv_path(bt_date)
            if not path.exists():
                self.logger.warning(f"No trades file for {bt_date} ({path}), skipping")
                return False
            return True

        source = getattr(self.ticker_params.data_source, "source", "")
        if not self.reader.has_day(self.ticker_params.symbols, bt_date, source):
            self.logger.warning(
                f"No trades in QuestDB for {bt_date} ({source}, "
                f"{self.ticker_params.symbols}), skipping"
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
            return CsvTicker(self.logger, self.ticker_params, handler, state, bt_date)
        return QuestDbTicker(
            self.logger, self.ticker_params, handler, state, bt_date, self.reader
        )

    def aggregator(
        self, params: AggregationParams, start_date: date, end_date: date
    ) -> TickAggregator:
        if self.reader is None:
            return CsvAggregator(
                self.logger, params, self.ticker_params, start_date, end_date
            )
        return QuestDbAggregator(
            self.logger, params, self.ticker_params, start_date, end_date, self.reader
        )

    def label(self, bt_date: str) -> str:
        """Where a day's trades came from, for BacktestResult.trades_file."""
        if self.reader is None:
            return str(self._csv_path(bt_date))
        data_source = self.ticker_params.data_source
        table = getattr(data_source, "table", "")
        source = getattr(data_source, "source", "")
        return f"questdb:{table}/{source}/{bt_date}"

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def __enter__(self) -> "TradeData":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
