import logging
import time
from typing import Callable, Dict, Optional

from almanac import QuestDbConfig, TradeReader

from api.models import QuestDbDataSource, TickerParams
from core.protocols import Ticker
from core.types import Tick

from .roll import ContractRoll
from .state import TickerState


def open_trade_reader(data_source: QuestDbDataSource) -> TradeReader:
    """Connect to the QuestDB that almanac writes, for QuestDbTicker to read from."""
    return TradeReader(
        QuestDbConfig(
            host=data_source.host,
            pg_port=data_source.pg_port,
            user=data_source.user,
            password=data_source.password,
            table=data_source.table,
        )
    )


class QuestDbTicker(Ticker):
    """
    Feeds one day of trades from QuestDB to the handler, with the same
    contract roll as CsvTicker. Almanac returns a day in Databento file order
    (split on receive time), so the ticks match CsvTicker's for the same
    date. The reader is passed in so one connection serves a whole backtest.
    start() returns after the day's last trade, and last_tick holds the
    final tick fed to the handler. Pass the run's ContractRoll to carry the
    active contract over from the previous day.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: TickerParams,
        handler: Callable[[Tick, logging.Logger, TickerState], None],
        state: TickerState,
        trade_date: str,
        reader: TradeReader,
        roll: Optional[ContractRoll] = None,
    ) -> None:
        data_source = params.data_source
        if data_source.kind != "questdb":
            raise ValueError(
                f"Invalid data_source for QuestDbTicker: {data_source.kind}"
            )

        self.logger = logger
        self.params = params
        self.data_source = data_source
        self.handler = handler
        self.state = state
        self.trade_date = trade_date
        self.reader = reader

        self.roll = roll if roll is not None else ContractRoll(logger, data_source)
        self.last_tick: Optional[Tick] = None

    @property
    def current_symbol(self) -> str:
        return self.roll.current_symbol

    @property
    def symbol_volumes(self) -> Dict[str, int]:
        return self.roll.symbol_volumes

    def start(self) -> None:
        self.roll.new_day()
        for row in self.reader.iter_day(
            self.data_source.symbols, self.trade_date, self.data_source.source
        ):
            if not self.roll.add(row.symbol, row.size, row.t):
                continue

            tick = Tick(
                t=row.t,
                price=row.price,
                size=row.size,
                side=row.side,
                symbol=row.symbol,
            )
            if self.data_source.throttle:
                time.sleep(self.data_source.throttle)
            self.last_tick = tick
            self.handler(tick, self.logger, self.state)
