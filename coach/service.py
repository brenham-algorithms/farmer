"""
The coach service: follows the noise_area farmer's ticks and every farmer's events
on Redis, and turns them into alerts (coach/alerts.py).
"""

import json
import logging
from typing import Any, Dict, List, Optional

import redis

from aggregators import build_aggregator
from api.models import (
    CoachSettings,
    FarmerConfig,
    NoiseAreaParams,
    RedisDataSource,
)
from core.journal import EVENTS_CHANNEL_PREFIX
from core.types import Tick
from farm.stale import SkipTicksBefore
from strategies.noise_area import NoiseArea
from tickers import TickerState, parse_trade

from .alerts import Alert, AlertSink, Publisher
from .candles import MinuteCandles
from .levels import MovingLevels
from .noise import NoiseContext
from .setups import SetupTracker
from .sizing import sizing_hint
from .volatility import Volatility
from .zone_tracker import ZoneTracker


class Coach:
    def __init__(
        self,
        noise: NoiseContext,
        tracker: SetupTracker,
        volatility: Volatility,
        sink: AlertSink,
        logger: logging.Logger,
        zones: Optional[ZoneTracker] = None,
        levels: Optional[MovingLevels] = None,
    ) -> None:
        self.noise = noise
        self.tracker = tracker
        self.volatility = volatility
        self.sink = sink
        self.logger = logger
        self.zones = zones
        self.levels = levels

    def _emit(self, alerts: List[Alert]) -> None:
        for alert in alerts:
            self.sink.emit(alert)

    def on_tick(self, tick: Tick) -> None:
        alerts = self.noise.on_tick(tick)
        self.volatility.on_tick(tick)
        alerts += self.tracker.on_tick(tick)
        if self.zones is not None:
            alerts += self.zones.on_tick(tick)
        if self.levels is not None:
            alerts += self.levels.on_tick(tick)
        self._emit(alerts)

    def on_event(self, event: Dict[str, Any]) -> None:
        self._emit(self.tracker.on_event(event))


def _label(contract_id: str) -> str:
    """CON.F.US.MNQ.H27 -> MNQ"""
    parts = contract_id.split(".")
    return parts[-2] if len(parts) >= 2 else contract_id


def build_coach(
    settings: CoachSettings,
    farmers: List[FarmerConfig],
    logger: logging.Logger,
    publisher: Optional[Publisher] = None,
    alerts_dir: Optional[str] = None,
) -> Coach:
    by_name = {f.name: f for f in farmers}
    name = settings.noise.farmer
    if name not in by_name:
        raise ValueError(f"coach.noise.farmer {name!r} is not in farmers")
    conf = by_name[name].strategy
    params = conf.strategy_params
    if not isinstance(params, NoiseAreaParams):
        raise ValueError(f"coach.noise.farmer {name!r} is not a noise_area farmer")
    if conf.ticker_params is None or not isinstance(
        conf.ticker_params.data_source, RedisDataSource
    ):
        raise ValueError(f"coach.noise.farmer {name!r} needs a redis data source")

    candles: List[Dict[str, Any]] = []
    if conf.aggregation_params is not None:
        candles = build_aggregator(conf, logger).get_candles()
    strategy = NoiseArea(logger, candles, params)
    volatility = Volatility(settings.volatility, candles)
    label = _label(conf.ticker_params.data_source.contract_id)
    noise = NoiseContext(strategy, settings.noise, label)

    def hint(t: Any) -> Optional[str]:
        now = volatility.now(t)
        if now is None:
            return None
        return sizing_hint(now[0], now[1], settings.sizing).text

    def atr(t: Any) -> Optional[float]:
        now = volatility.now(t)
        return None if now is None else now[0]

    tracker = SetupTracker(settings.signals, noise, name, hint)
    zones = ZoneTracker(
        settings.zones,
        MinuteCandles(candles, settings.zones.lookback_days),
        noise,
        atr,
        label,
    )
    levels = MovingLevels(settings.levels, candles, label)
    sink = AlertSink(settings.alerts, logger, publisher, alerts_dir)
    return Coach(noise, tracker, volatility, sink, logger, zones, levels)


def run(
    coach: Coach,
    data_source: RedisDataSource,
    client: "redis.Redis",
    logger: logging.Logger,
) -> None:
    """Blocks until KeyboardInterrupt."""
    ticks_channel = f"ticks:{data_source.contract_id}"
    events_pattern = f"{EVENTS_CHANNEL_PREFIX}*"
    pubsub = client.pubsub()
    pubsub.subscribe(ticks_channel)
    pubsub.psubscribe(events_pattern)
    logger.info(f"coach subscribed to {ticks_channel} and {events_pattern}")

    # Ticks stamped before the coach started are stale (see farm/stale.py)
    state = TickerState(strategy=None)  # type: ignore[arg-type]
    on_tick = SkipTicksBefore(lambda tick, lg, st: coach.on_tick(tick))
    try:
        for message in pubsub.listen():
            try:
                if message["type"] == "message":
                    tick = parse_trade(message["data"])
                    if tick is not None:
                        on_tick(tick, logger, state)
                elif message["type"] == "pmessage":
                    coach.on_event(json.loads(message["data"]))
            except Exception:
                logger.exception("coach: failed to handle a message")
    except KeyboardInterrupt:
        logger.info("coach stopped")
    finally:
        pubsub.close()
