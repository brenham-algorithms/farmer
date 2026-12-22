import logging
from typing import Optional

from aggregators import build_aggregator
from api.models import StrategyConfig
from core import Ticker
from core.journal import Journal, JournalingHandler, journal_signals
from order_managers import ProjectXOrderManager
from strategies import build_strategy
from tickers import ProjectXTicker, RedisTicker, TickerState

from .stale import SkipTicksBefore


class Farmer:
    def __init__(
        self,
        logger: logging.Logger,
        strategy_conf: StrategyConfig,
        journal: Optional[Journal] = None,
    ):
        if strategy_conf.ticker_params is None:
            raise ValueError("ticker_params must be provided in strategy_conf")

        self.logger = logger
        self.strategy_conf = strategy_conf

        self.candles = []
        if strategy_conf.aggregation_params is not None:
            # Seeding candles from the ProjectX API, or from replayed trades
            # (e.g. the QuestDB that almanac records)
            self.candles = build_aggregator(strategy_conf, logger).get_candles()

        self.strategy = build_strategy(strategy_conf, logger, self.candles)

        # Strategies that write their own journal events have a journal attribute
        self.journal = journal or Journal.null()
        if hasattr(self.strategy, "journal"):
            self.strategy.journal = self.journal
        if self.journal.enabled:
            journal_signals(self.strategy, self.journal)

        live_handler = self.strategy.get_live_handler()
        self.journaling: Optional[JournalingHandler] = None
        if self.journal.enabled:
            self.journaling = JournalingHandler(live_handler, self.journal)
            live_handler = self.journaling
        # Outermost, so stale ticks reach neither the strategy nor the journal
        live_handler = SkipTicksBefore(live_handler)

        self.order_manager = None
        if (
            strategy_conf.order_manager_params is not None
            and strategy_conf.order_manager_params.enabled
        ):
            if strategy_conf.order_manager_params.kind == "projectx":
                self.order_manager = ProjectXOrderManager(
                    logger,
                    strategy_conf.order_manager_params,
                )

        self.handler_state: TickerState = TickerState(
            strategy=self.strategy,
            total_pnl=0.00,
            position=None,
            order_manager=self.order_manager,
        )

        self.ticker: Ticker
        if strategy_conf.ticker_params.data_source.kind == "projectx":
            self.ticker = ProjectXTicker(
                logger,
                strategy_conf.ticker_params,
                live_handler,
                self.handler_state,
            )
        elif strategy_conf.ticker_params.data_source.kind == "redis":
            self.ticker = RedisTicker(
                logger,
                strategy_conf.ticker_params,
                live_handler,
                self.handler_state,
            )
        else:
            raise ValueError(
                f"Invalid data source for Farmer: {strategy_conf.ticker_params.data_source.kind}"
            )

    def start(self):
        if self.journaling:
            data_source = self.strategy_conf.ticker_params.data_source
            self.journaling.start(
                strategy=self.strategy_conf.strategy_params.kind,
                contract_id=getattr(data_source, "contract_id", None),
                order_manager=self.order_manager is not None,
                seeded_candles=len(self.candles),
                params=self.strategy_conf.strategy_params.model_dump(mode="json"),
            )

        if self.order_manager:
            self.order_manager.start()

        self.ticker.start()

        # ticker.start() returns after KeyboardInterrupt
        self._shutdown()

    def _shutdown(self):
        if self.journaling:
            self.journaling.stop(self.handler_state)
        if self.order_manager and self.handler_state.position is not None:
            self.logger.info("Open position detected on shutdown — closing")
            self.order_manager.close_position()
        if self.order_manager:
            self.order_manager.stop()
