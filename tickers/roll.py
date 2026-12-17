import logging
from datetime import datetime
from typing import Dict

from api.models import TickerParams


class ContractRoll:
    """
    Picks the active contract from a day of trades across several contract
    months. Starts on params.start_symbol and switches to whichever listed
    symbol leads cumulative volume, once total volume reaches
    min_total_volume and the lead is at least abs_margin contracts or
    pct_margin of the current symbol's volume.
    """

    def __init__(self, logger: logging.Logger, params: TickerParams) -> None:
        self.logger = logger
        self.params = params
        self.current_symbol: str = params.start_symbol
        self.symbol_volumes: Dict[str, int] = {symbol: 0 for symbol in params.symbols}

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
