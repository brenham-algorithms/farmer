import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable, Optional

from core.types import Tick

if TYPE_CHECKING:
    from tickers import TickerState

Handler = Callable[[Tick, logging.Logger, "TickerState"], None]


class SkipTicksBefore:
    """
    Wraps a live handler and drops ticks stamped before the farmer started. A live feed
    should only deliver trades from after it subscribed, but a stale trade can arrive
    later (e.g. a 15:59:58 CT trade delivered during the daily break), and acting on it
    fills at an old price and starts the journal's session from the wrong tick.
    tolerance allows for clock differences between the exchange and this machine.
    """

    def __init__(
        self,
        handler: Handler,
        cutoff: Optional[datetime] = None,
        tolerance: timedelta = timedelta(seconds=5),
    ) -> None:
        self.handler = handler
        self.cutoff = (cutoff or datetime.now(timezone.utc)) - tolerance
        self.dropped = 0

    def __call__(self, tick: Tick, logger: logging.Logger, state: "TickerState"):
        if tick.t < self.cutoff:
            # Log the first of each run, not every tick of it
            if self.dropped == 0:
                logger.warning(
                    f"dropping ticks from before the farmer started: {tick.t} "
                    f"price {tick.price} {tick.symbol}"
                )
            self.dropped += 1
            return
        if self.dropped:
            logger.info(
                f"dropped {self.dropped} tick(s) from before the farmer started"
            )
            self.dropped = 0
        self.handler(tick, logger, state)
