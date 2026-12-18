import logging
from datetime import datetime, timedelta

from api.models import StrategyConfig
from core import Aggregator

from .csv import CsvAggregator
from .projectx import ProjectXAggregator
from .questdb import QuestDbAggregator


def build_aggregator(
    strategy_conf: StrategyConfig, logger: logging.Logger
) -> Aggregator:
    params = strategy_conf.aggregation_params
    if params is None:
        raise ValueError("Aggregation parameters are required for this strategy")

    kind = params.data_source.kind
    if kind == "projectx":
        return ProjectXAggregator(logger, params)

    if kind not in ("csv", "questdb"):
        raise ValueError(f"Unsupported data_source: {kind}")

    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=params.lookback_days)
    if kind == "csv":
        return CsvAggregator(logger, params, start_date, end_date)
    return QuestDbAggregator(logger, params, start_date, end_date)
