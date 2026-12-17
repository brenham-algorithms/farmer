from __future__ import annotations

import csv
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional

from api.models import TickerParams
from core.protocols import Ticker
from core.types import Tick

from .roll import ContractRoll
from .state import TickerState


# Helper that prunes down to the mircosecond and returns a datetime object
def _parse_ts_event(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1]
    if "." in ts:
        base, frac = ts.split(".", 1)
        ts = f"{base}.{(frac + '000000')[:6]}"
    return datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)


class CsvTicker(Ticker):
    """
    Feeds trade ticks from one day's CME-style CSV (GLBX MDP3 trades dump)
    to the handler. You can throttle playback via 'throttle' or run full
    speed. start() returns at the end of the file, and last_tick holds the
    final tick fed to the handler.
    """

    def __init__(
        self,
        logger: logging.Logger,
        params: TickerParams,
        handler: Callable[[Tick, logging.Logger, TickerState], None],
        state: TickerState,
        trade_date: str,
    ) -> None:
        if params.data_source.kind != "csv":
            raise ValueError(
                f"Invalid data_source for CsvTicker: {params.data_source.kind}"
            )

        self.logger = logger
        self.params = params
        self.handler = handler
        self.state = state

        self.trade_path = Path(
            f"{params.data_source.data_dir}/glbx-mdp3-{trade_date}.trades.csv"
        )
        self.roll = ContractRoll(logger, params)
        self.last_tick: Optional[Tick] = None

    @property
    def current_symbol(self) -> str:
        return self.roll.current_symbol

    @property
    def symbol_volumes(self) -> Dict[str, int]:
        return self.roll.symbol_volumes

    def _rows(self) -> Iterable[Tick]:
        with self.trade_path.open("r", newline="") as f:
            r = csv.reader(f)
            header = next(r)
            idx = {name: i for i, name in enumerate(header)}
            ts_event_i = idx["ts_event"]
            action_i = idx["action"]
            side_i = idx["side"]
            price_i = idx["price"]
            size_i = idx["size"]
            symbol_i = idx["symbol"]

            for row in r:
                try:
                    # We are only interested in trade events
                    if row[action_i] != "T":
                        continue

                    # Ignore irrelevant symbols
                    if row[symbol_i] not in self.params.symbols:
                        continue

                    t = _parse_ts_event(row[ts_event_i])

                    # Track volume per symbol and skip trades outside the active contract
                    if not self.roll.add(row[symbol_i], int(row[size_i]), t):
                        continue

                    yield Tick(
                        t=t,
                        price=float(row[price_i]),
                        size=int(float(row[size_i])),
                        side=row[side_i],
                        symbol=row[symbol_i],
                    )
                except Exception as e:
                    self.logger.error(f"Error parsing row: {row}, error: {e}")
                    continue

    def start(self) -> None:
        for tick in self._rows():
            if self.params.throttle:
                time.sleep(self.params.throttle)
            self.last_tick = tick
            self.handler(tick, self.logger, self.state)
