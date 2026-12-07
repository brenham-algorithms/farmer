import logging
from typing import Any, Dict, List

from api.models import StrategyConfig
from core import Strategy

from .absorption_bounce import AbsorptionBounce
from .absorption_scanner import AbsorptionScanner
from .absorption_scanner_with_delta import AbsorptionScannerWithDelta
from .daily_reversal import DailyReversal
from .day_type_monitor import DayTypeMonitor
from .delta_scanner import DeltaScanner
from .ema_bounce import EmaBounce
from .ema_mean_reversion import EmaMeanReversion
from .ema_mean_reversion_confirmed import EmaMeanReversionConfirmed
from .exhaustion_fade import ExhaustionFade
from .gap_fill import GapFill
from .noise_area import NoiseArea
from .opening_range_breakout import OpeningRangeBreakout
from .prior_day_hl_bounce import PriorDayHlBounce
from .static_bounce import StaticBounce
from .static_level_bounce import StaticLevelBounce
from .static_level_bounce_confirmed_exit import StaticLevelBounceConfirmedExit
from .vwap_cascade_reversal import VwapCascadeReversal
from .vwap_diagnostic import VwapDiagnostic
from .vwap_mean_reversion import VwapMeanReversion
from .vwap_mean_reversion_ladder import VwapMeanReversionLadder
from .wick_reversal import WickReversal


def build_strategy(
    config: StrategyConfig, logger: logging.Logger, candles: List[Dict[str, Any]]
) -> Strategy:
    if config.strategy_params.kind == "static_bounce":
        return StaticBounce(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "mean_reversion_ema":
        return EmaMeanReversion(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "ema_mean_reversion_confirmed":
        return EmaMeanReversionConfirmed(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "vwap_mean_reversion":
        return VwapMeanReversion(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "vwap_mean_reversion_ladder":
        return VwapMeanReversionLadder(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "vwap_cascade_reversal":
        return VwapCascadeReversal(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "vwap_diagnostic":
        return VwapDiagnostic(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "orb":
        return OpeningRangeBreakout(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "static_level_bounce":
        return StaticLevelBounce(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "static_level_bounce_confirmed_exit":
        return StaticLevelBounceConfirmedExit(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "absorption_bounce":
        return AbsorptionBounce(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "wick_reversal":
        return WickReversal(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "ema_bounce":
        return EmaBounce(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "prior_day_hl_bounce":
        return PriorDayHlBounce(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "absorption_scanner":
        return AbsorptionScanner(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "absorption_scanner_with_delta":
        return AbsorptionScannerWithDelta(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "delta_scanner":
        return DeltaScanner(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "exhaustion_fade":
        return ExhaustionFade(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "gap_fill":
        return GapFill(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "noise_area":
        return NoiseArea(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "daily_reversal":
        return DailyReversal(logger, candles, config.strategy_params)
    elif config.strategy_params.kind == "day_type_monitor":
        return DayTypeMonitor(logger, candles, config.strategy_params)
    else:
        raise ValueError(f"Unsupported strategy kind: {config.strategy_params.kind}")
