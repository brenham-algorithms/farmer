import logging
from datetime import datetime
from typing import Dict

from api.models import HistoricalDataSource


class ContractRoll:
    """
    Picks the active contract from a day of trades across several contract
    months. Starts on roll.start_symbol and switches to whichever listed
    symbol leads cumulative volume, once total volume reaches
    min_total_volume and the lead is at least abs_margin contracts or
    pct_margin of the current symbol's volume.

    Volumes are counted per day (new_day() resets them) but the active
    contract carries over, so pass one ContractRoll to each day's ticker to
    carry the contract through a run.
    """

    def __init__(
        self, logger: logging.Logger, data_source: HistoricalDataSource
    ) -> None:
        self.logger = logger
        self.symbols = data_source.symbols
        self.params = data_source.roll
        self.current_symbol: str = self.params.start_symbol
        self.symbol_volumes: Dict[str, int] = {}
        self.new_day()

    def new_day(self) -> None:
        self.symbol_volumes = {symbol: 0 for symbol in self.symbols}

    def add(self, symbol: str, size: int, t: datetime) -> bool:
        """
        Count a trade of a listed symbol, switch contracts if another one has
        taken the lead, and return whether the trade is in the active contract.
        """
        self.symbol_volumes[symbol] += size

        leader = max(self.symbol_volumes, key=lambda s: self.symbol_volumes[s])
        if leader != self.current_symbol:
            total = sum(self.symbol_volumes.values())
            lead = (
                self.symbol_volumes[leader] - self.symbol_volumes[self.current_symbol]
            )

            if total >= self.params.min_total_volume and (
                lead >= self.params.abs_margin
                or self.symbol_volumes[leader]
                >= self.symbol_volumes[self.current_symbol]
                * (1 + self.params.pct_margin)
            ):
                self.logger.info(
                    f"Switching from {self.current_symbol} to {leader} at {t.isoformat()} with volumes: {self.symbol_volumes}"
                )
                self.current_symbol = leader

        return symbol == self.current_symbol
