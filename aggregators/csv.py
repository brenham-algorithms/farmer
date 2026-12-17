import logging
import re
from datetime import date
from pathlib import Path
from typing import List

from api.models import AggregationParams, TickerParams
from tickers import CsvTicker, TickerState

from .ticks import TickAggregator, _aggregator_handler

FNAME_PREFIX = "glbx-mdp3-"
FNAME_POSTFIX = ".trades.csv"
FNAME_RE = re.compile(rf"{re.escape(FNAME_PREFIX)}(\d{{8}}){re.escape(FNAME_POSTFIX)}$")


# Helper that parses YYYYMMDD string into a date object
def _parse_yyyymmdd(s: str) -> date:
    """
    Parses a YYYYMMDD string into a date object.
    """
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


class CsvAggregator(TickAggregator):
    """
    Aggregator that streams trade ticks from one or more CSV files via CsvTicker and builds OHLCV candles in-memory.
    The bucket timestamp is the floor of the tick time to the nearest candle length.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: AggregationParams,
        ticker_params: TickerParams,
        start_date: date,
        end_date: date,
    ) -> None:
        if ticker_params.data_source.kind != "csv":
            raise ValueError(
                f"Invalid data source for CsvAggregator: {ticker_params.data_source.kind}"
            )

        super().__init__(logger, params, ticker_params, start_date, end_date)
        self.data_dir = Path(ticker_params.data_source.data_dir)

    def _dates(self) -> List[date]:
        # Collect matching files by filename date
        dates: List[date] = []
        for path in sorted(self.data_dir.glob("glbx-mdp3-*.trades.csv")):
            m = FNAME_RE.search(path.name)
            if not m:
                continue
            d = _parse_yyyymmdd(m.group(1))
            if self.start_date <= d <= self.end_date:
                dates.append(d)
        return dates

    def _ticker(self, state: TickerState, trade_date: str) -> CsvTicker:
        return CsvTicker(
            self.logger, self.ticker_params, _aggregator_handler, state, trade_date
        )
