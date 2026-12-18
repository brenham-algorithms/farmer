import logging
import re
from datetime import date
from pathlib import Path
from typing import List, Optional

from api.models import AggregationParams, TickerParams
from tickers import ContractRoll, CsvTicker, TickerState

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
        start_date: date,
        end_date: date,
        roll: Optional[ContractRoll] = None,
    ) -> None:
        super().__init__(logger, params, start_date, end_date, roll)
        data_source = params.data_source
        if data_source.kind != "csv":
            raise ValueError(
                f"Invalid data source for CsvAggregator: {data_source.kind}"
            )

        self.data_dir = Path(data_source.data_dir)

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
            self.logger,
            TickerParams(data_source=self.params.data_source),
            _aggregator_handler,
            state,
            trade_date,
            self.roll,
        )
