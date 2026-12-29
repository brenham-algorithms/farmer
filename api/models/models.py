from datetime import datetime, timedelta
from typing import Dict, List, Literal, Optional, Union

from pydantic import BaseModel


class StaticBounceParams(BaseModel):
    tick_size: float
    tick_value: float
    proximity_threshold: int
    reward_ticks: int
    risk_ticks: int
    tick_tolerance: int
    kind: Literal["static_bounce"] = "static_bounce"
    min_separation: int = 10
    top_n: int = 10
    decay_half_life_days: float = 15.0
    precision: int = 2


class EmaMeanReversionParams(BaseModel):
    tick_size: float
    tick_value: float
    entry_distance_ticks: int  # min ticks from EMA to trigger entry
    risk_ticks: int  # stop loss distance from entry in ticks
    kind: Literal["mean_reversion_ema"] = "mean_reversion_ema"
    precision: int = 2
    ema_period: int = 20  # EMA lookback in candles
    atr_period: int = 14  # ATR lookback in candles (14 is the standard)
    candle_length: int = 5  # minutes per candle (must match aggregation_params)
    reward_ticks: int = 0  # only used when target_ema is False
    target_ema: bool = True  # TP at the EMA level itself
    cooldown_seconds: int = 300  # seconds between trades
    max_distance_ticks: Optional[int] = (
        None  # skip entries if price is too far (knife-catcher guard)
    )
    max_atr: Optional[float] = None  # skip entries when ATR exceeds this value


class VwapMeanReversionParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["vwap_mean_reversion"] = "vwap_mean_reversion"
    precision: int = 2
    session_reset_hour: int = 17
    session_reset_minute: int = 0
    entry_std_dev: float = 2.0
    max_std_dev: float = 4.0
    min_std_dev: Optional[float] = None
    risk_ticks: int = 40
    min_session_volume: int = 1000
    attempt_seconds: int = 30
    delta_ratio_threshold: float = 0.15
    min_response_ticks: int = 2
    cooldown_seconds: int = 300
    min_attempt_volume: int = 0
    min_absorbed_volume: int = 0
    absorption_ticks: int = 2


class VwapMeanReversionLadderParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["vwap_mean_reversion_ladder"] = "vwap_mean_reversion_ladder"
    precision: int = 2

    # Session
    session_reset_hour: int = 17
    session_reset_minute: int = 0

    # Entry ladder bands (in standard deviations from VWAP)
    entry_std_1: float = 2.0
    size_std_1: int = 1
    entry_std_2: float = 2.5
    size_std_2: int = 1
    entry_std_3: float = 3.0
    size_std_3: int = 2
    max_std_dev: float = 4.0
    min_std_dev_value: Optional[float] = None

    # TP ladder bands (price must cross INSIDE these bands toward VWAP)
    # After hitting tp_std_2, any contracts that remain close at VWAP
    tp_std_3: float = 2.0  # cut size_std_3 at this band
    tp_std_2: float = 1.0  # cut size_std_2 at this band

    # Risk
    risk_ticks: int = 80  # hard stop from first entry, all contracts

    # Session filter
    min_session_volume: int = 1000

    # Cooldown filter
    cooldown_seconds: int = 300

    # Seeding behavior for vwap
    seed_vwap: bool = False

    # Optional entry cutoff (America/Chicago): no new positions from this time until the
    # next session reset. Open positions keep their exits; adds_after_cutoff controls
    # whether they can still add ladder levels.
    entry_cutoff_hour: Optional[int] = None
    entry_cutoff_minute: int = 0
    adds_after_cutoff: bool = True


class OrbParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["orb"] = "orb"
    precision: int = 2

    # Opening range (OR): the first or_minutes of the RTH session. The defaults follow
    # Zarattini, Barbon & Aziz (2024), "A Profitable Day Trading Strategy For The U.S.
    # Equity Market": 5-minute OR, trade only in the direction of the OR candle (no trade
    # on a doji), stop entry at the OR high/low, stop 10% of the 14-day ATR, exit at the close.
    or_minutes: int = 5
    follow_or_candle: bool = True  # False: take whichever side breaks first

    # Stop: "atr" = stop_atr_fraction x ATR(atr_days) of RTH sessions from the entry;
    # "range" = the other side of the OR (Zarattini & Aziz 2023, QQQ)
    stop_mode: Literal["atr", "range"] = "atr"
    stop_atr_fraction: float = 0.10
    atr_days: int = 14

    # Optional target as a multiple of the entry-to-stop distance (the QQQ paper used 10).
    # None holds to the time exit.
    target_r: Optional[float] = None

    # Optional filter: skip the day if the OR is narrower or wider than these fractions of
    # the ATR (not part of the papers; None disables)
    min_or_atr: Optional[float] = None
    max_or_atr: Optional[float] = None

    direction: Optional[Literal["LONG", "SHORT"]] = None  # None trades both sides
    num_contracts: int = 1

    # Sessions (America/Chicago). No entries at or after the flat time.
    rth_start_hour: int = 8
    rth_start_minute: int = 30
    rth_end_hour: int = 15
    rth_end_minute: int = 0
    flat_hour: int = 14
    flat_minute: int = 59

    # Data hygiene
    skip_dates: List[str] = []  # YYYYMMDD, e.g. continuous-contract roll days
    min_session_minutes: int = (
        300  # Shorter sessions (half days) are left out of the ATR
    )
    max_open_delay_minutes: int = (
        2  # The session's first trade must be this close to the open
    )


class StaticLevelBounceParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["static_level_bounce"] = "static_level_bounce"
    precision: int = 2

    # The level
    level: float
    support: bool = True
    resistance: bool = True

    # Zone definition (ticks above and below the level)
    ticks_above: int = 4
    ticks_below: int = 4

    # Risk/reward (in ticks)
    reward_ticks: int = 20
    risk_ticks: int = 10

    # Position sizing
    num_contracts: int = 1

    # Confirmation
    attempt_seconds: int = 30
    delta_ratio_threshold: float = 0.15
    min_response_ticks: int = 2
    min_attempt_volume: int = 50
    min_absorption_ratio: float = (
        0.0  # 0 = disabled; e.g. 0.20 = 20% of volume must be absorbed
    )
    absorption_ticks: int = 2
    cooldown_seconds: int = 300


class StaticLevelBounceConfirmedExitParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["static_level_bounce_confirmed_exit"] = (
        "static_level_bounce_confirmed_exit"
    )
    precision: int = 2

    # The level
    level: float
    support: bool = True
    resistance: bool = True

    # Zone definition
    ticks_above: int = 4
    ticks_below: int = 4

    # Hard stop safety net (in ticks from entry)
    risk_ticks: int = 40

    # Position sizing
    num_contracts: int = 1

    # Entry confirmation
    entry_attempt_seconds: int = 30
    entry_delta_ratio_threshold: float = 0.15
    entry_min_response_ticks: int = 2
    entry_min_attempt_volume: int = 50
    entry_min_absorption_ratio: float = 0.0
    entry_absorption_ticks: int = 2

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.15
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 50
    exit_min_absorption_ratio: float = 0.0
    exit_absorption_ticks: int = 2

    cooldown_seconds: int = 300


class EmaMeanReversionConfirmedParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["ema_mean_reversion_confirmed"] = "ema_mean_reversion_confirmed"
    precision: int = 4

    # EMA
    ema_period: int = 20
    candle_length: int = 5

    # ATR; optional volatility filter
    atr_period: int = 56
    max_atr: Optional[float] = None

    # Entry distance
    entry_distance_ticks: int = 50
    max_distance_ticks: Optional[int] = None

    # Hard stop safety net
    risk_ticks: int = 500

    # Entry confirmation
    entry_attempt_seconds: int = 30
    entry_delta_ratio_threshold: float = -0.15
    entry_min_response_ticks: int = 4
    entry_min_attempt_volume: int = 50
    entry_min_absorption_ratio: float = 0.40
    entry_absorption_ticks: int = 4

    cooldown_seconds: int = 300


class VwapCascadeReversalParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["vwap_cascade_reversal"] = "vwap_cascade_reversal"
    precision: int = 2

    # VWAP zone
    zone_ticks: int = 8  # how close to VWAP = "at VWAP"
    scan_ticks: int = 80  # how far above/below VWAP to scan for trapped delta
    bucket_ticks: int = 4  # delta profile bucket size

    # Trapped detection
    min_trapped_delta: int = 200  # minimum net delta to consider traders trapped

    # Cascade detection
    cascade_volume_spike: int = 500  # volume on the continuation move
    cascade_delta_ratio: float = 0.30  # how directional the cascade must be

    # Position
    num_contracts: int = 1
    reward_ticks: int = 40
    risk_ticks: int = 20

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_min_absorption_ratio: float = 0.0
    exit_absorption_ticks: int = 2

    # Session
    session_reset_hour: int = 17
    session_reset_minute: int = 0
    seed_from_candles: bool = False

    cooldown_seconds: int = 300

    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None


class VwapDiagnosticParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["vwap_diagnostic"] = "vwap_diagnostic"
    precision: int = 2
    session_reset_hour: int = 17
    session_reset_minute: int = 0
    seed_from_candles: bool = False


class AbsorptionBounceParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["absorption_bounce"] = "absorption_bounce"
    precision: int = 2

    # Level definition
    level: float
    support: bool = True
    resistance: bool = True

    # Zone definition
    ticks_above: int = 8
    ticks_below: int = 8

    # Risk/reward
    risk_ticks: int = 40
    reward_ticks: int = 400  # set high to effectively disable
    num_contracts: int = 1

    # Entry confirmation
    entry_attempt_seconds: int = 30
    entry_delta_ratio_threshold: float = -0.15
    entry_min_response_ticks: int = 2
    entry_min_attempt_volume: int = 200
    entry_min_absorption_ratio: float = 0.40

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Standard cooldown filter
    cooldown_seconds: int = 300

    # Optional parameters
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None


class WickReversalParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["wick_reversal"] = "wick_reversal"
    precision: int = 2

    # Candle timeframe
    candle_minutes: int = 1

    # Wick detection
    min_wick_ticks: int = 80

    # Both-wicks filter; if shorter/longer >= this, skip
    wick_ratio_threshold: float = 0.75

    # Position sizing
    num_contracts: int = 2

    # Stop loss as percentage of wick length
    stop_wick_pct: float = 0.50

    # Take profit as percentage of wick length
    tp_wick_pct: float = 1.0
    tp_contracts: int = 1

    # Trailing stop as percentage of wick length after TP hit
    trail_wick_pct: float = 0.50

    # Daily limits; dollars; realized only
    daily_loss_limit: float = -200.0
    daily_tp_limit: float = 500.0

    # Session
    session_reset_hour: int = 17
    session_reset_minute: int = 0

    # Volume filters
    min_candle_volume: Optional[int] = None
    max_candle_volume: Optional[int] = None

    # Time filters
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None
    trading_start_minute: int = 0  # e.g. 8:30 CT RTH open = hour 8, minute 30
    trading_end_minute: int = 0

    # Lookback for filtering on isolated highs and lows
    lookback_candles: Optional[int] = None


class EmaBounceParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["ema_bounce"] = "ema_bounce"
    precision: int = 2

    # EMA
    ema_period: int = 200
    candle_length: int = 1

    # Position sizing
    num_contracts: int = 1

    # Zone around EMA in ticks
    zone_ticks: int = 8

    # Risk and reward in ticks
    risk_ticks: int = 40
    reward_ticks: int = 40

    # Re-entry distance; ticks from EMA after trade completes
    re_entry_distance_ticks: int = 20

    # Confirmation; set use_confirmation=False to disable
    use_confirmation: bool = True
    entry_attempt_seconds: int = 30
    entry_delta_ratio_threshold: float = -0.15
    entry_min_response_ticks: int = 2
    entry_min_attempt_volume: int = 200
    entry_min_absorption_ratio: float = 0.40

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Trading hours
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None

    # Session
    session_reset_hour: int = 17
    session_reset_minute: int = 0


class PriorDayHlBounceParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["prior_day_hl_bounce"] = "prior_day_hl_bounce"
    precision: int = 2

    # Levels
    support: bool = True
    resistance: bool = True

    # Zone around PDH/PDL (in ticks)
    zone_ticks: int = 8

    # Risk/reward (in ticks)
    risk_ticks: int = 40
    reward_ticks: int = 60

    # Position sizing
    num_contracts: int = 1

    # Confirmation
    use_confirmation: bool = True
    entry_attempt_seconds: int = 30
    entry_delta_ratio_threshold: float = -0.15
    entry_min_response_ticks: int = 2
    entry_min_attempt_volume: int = 200
    entry_min_absorption_ratio: float = 0.40

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Trading hours
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None

    # Session
    session_reset_hour: int = 17
    session_reset_minute: int = 0
    cooldown_seconds: int = 300


class AbsorptionScannerParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["absorption_scanner"] = "absorption_scanner"
    precision: int = 2

    # Rolling window
    window_seconds: int = 60
    bucket_ticks: int = 4

    # Detection thresholds
    min_absorption_ratio: float = 0.40
    min_window_volume: int = 200
    max_window_volume: Optional[int] = None
    proximity_ticks: int = 8

    # Position sizing
    num_contracts: int = 1

    # Risk/reward
    risk_ticks: int = 40
    reward_ticks: int = 400  # set high to rely on confirmed exit

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Direction filter
    direction: Optional[str] = None  # "LONG", "SHORT", or None for both

    cooldown_seconds: int = 300

    # Daily limits
    daily_loss_limit: float = -500.0
    daily_tp_limit: float = 500.0
    session_reset_hour: int = 17
    session_reset_minute: int = 0

    # Trading hours
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None
    trading_start_minute: int = 0  # e.g. 8:30 CT RTH open = hour 8, minute 30
    trading_end_minute: int = 0

    # Opposing-flow filter: only take signals that follow aggression against the trade.
    # Flow = net delta / volume over the last flow_lookback_minutes completed 1-minute bars,
    # signed in the trade's direction. A signal passes if flow <= -min_opposing_flow.
    flow_lookback_minutes: int = 15
    min_opposing_flow: Optional[float] = None  # e.g. 0.06; None disables the filter


class AbsorptionScannerWithDeltaParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["absorption_scanner_with_delta"] = "absorption_scanner_with_delta"
    precision: int = 2

    # Rolling window
    window_seconds: int = 60
    bucket_ticks: int = 4

    # Absorption detection thresholds
    min_absorption_ratio: float = 0.40
    min_window_volume: int = 200
    max_window_volume: Optional[int] = None
    proximity_ticks: int = 8

    # Delta confirmation (phase 2)
    delta_confirmation_seconds: int = 30
    delta_confirmation_threshold: float = 0.15
    delta_confirmation_min_volume: int = 100

    # Position sizing
    num_contracts: int = 1

    # Risk/reward
    risk_ticks: int = 40
    reward_ticks: int = 400

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Direction filter
    direction: Optional[str] = None  # "LONG", "SHORT", or None for both

    # Daily limits
    daily_loss_limit: float = -500.0
    daily_tp_limit: float = 500.0
    session_reset_hour: int = 17
    session_reset_minute: int = 0

    # Trading hours
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None

    cooldown_seconds: int = 300


class DeltaScannerParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["delta_scanner"] = "delta_scanner"
    precision: int = 2

    # Rolling window
    window_seconds: int = 60

    # Detection thresholds
    delta_ratio_threshold: float = 0.60
    min_window_volume: int = 200
    max_window_volume: Optional[int] = None

    # Position sizing
    num_contracts: int = 1

    # Risk/reward
    risk_ticks: int = 40
    reward_ticks: int = 400

    # Exit confirmation
    exit_attempt_seconds: int = 30
    exit_delta_ratio_threshold: float = 0.60
    exit_min_response_ticks: int = 2
    exit_min_attempt_volume: int = 200
    exit_absorption_ticks: int = 2

    # Direction filter
    direction: Optional[str] = None  # "LONG", "SHORT", or None for both

    cooldown_seconds: int = 300

    # Daily limits
    daily_loss_limit: float = -500.0
    daily_tp_limit: float = 500.0
    session_reset_hour: int = 17
    session_reset_minute: int = 0

    # Trading hours
    trading_start_hour: Optional[int] = None
    trading_end_hour: Optional[int] = None


class ExhaustionFadeParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["exhaustion_fade"] = "exhaustion_fade"
    precision: int = 2

    # Signal bar construction
    lookback_bars: int = 30  # Bar must take out the high/low of the prior N bars
    atr_period: int = 30
    volume_avg_period: int = 30

    # Exhaustion filters (evaluated on the completed 1-minute bar)
    min_volume_multiple: float = 1.5  # Bar volume vs rolling average
    min_delta_ratio: float = 0.0  # Aggressors must push into the extreme...
    max_delta_ratio: float = (
        0.15  # ...but not dominate it (strong initiative continues)
    )
    max_close_position: float = (
        0.40  # Close within this fraction of the bar from the far end
    )
    direction: Optional[Literal["LONG", "SHORT"]] = None  # None trades both sides

    # Position sizing
    num_contracts: int = 1
    use_brackets: bool = False

    # Risk/reward in ATR multiples
    stop_atr_multiple: float = 3.0
    target_atr_multiple: float = 2.5

    # Trading windows (America/Chicago)
    entry_start_hour: int = 8
    entry_start_minute: int = 45
    entry_end_hour: int = 14
    entry_end_minute: int = 0
    flat_hour: int = 14
    flat_minute: int = 59

    cooldown_minutes: int = 15

    # Optional session guards
    max_trades_per_session: Optional[int] = None
    daily_loss_limit: Optional[float] = None
    session_reset_hour: int = 17
    session_reset_minute: int = 0


class GapFillParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["gap_fill"] = "gap_fill"
    precision: int = 2

    # Gap definition: the entry-time price vs the prior RTH session's last trade before
    # rth_end. Gap size is measured against the prior session's RTH range (high - low).
    min_gap_range_ratio: float = 0.5  # |gap| / prior RTH range must be at least this
    max_gap_range_ratio: Optional[float] = None
    min_gap_points: Optional[float] = None
    direction: Optional[Literal["LONG", "SHORT"]] = None  # None trades both sides

    # Exits as multiples of the gap, measured from the entry price
    fill_fraction: float = 1.0  # Target: 1.0 = the prior close, 0.5 = half the gap
    stop_gap_multiple: float = 1.0  # Stop distance beyond the entry, against the fade
    max_stop_points: Optional[float] = None  # Skip the trade if the stop would be wider

    # Position sizing
    num_contracts: int = 1
    use_brackets: bool = False

    # Sessions and windows (America/Chicago)
    rth_start_hour: int = 8
    rth_start_minute: int = 30
    rth_end_hour: int = 15
    rth_end_minute: int = 0
    entry_hour: int = 8
    entry_minute: int = 30
    max_entry_delay_minutes: int = (
        5  # Don't enter if the first tick arrives later than this
    )
    flat_hour: int = 14
    flat_minute: int = 59

    # Data hygiene
    skip_dates: List[str] = []  # YYYYMMDD, e.g. continuous-contract roll days
    min_prior_session_minutes: int = 300  # Skip after half days / partial data
    max_prior_session_age_days: int = (
        5  # Prior session must be this recent (calendar days)
    )


class NoiseAreaParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["noise_area"] = "noise_area"
    precision: int = 2

    # Noise area (Zarattini, Aziz & Barbon 2024): for each minute of the session,
    # sigma = mean over the last lookback_days sessions of |price / open - 1| at that minute.
    # Upper = max(open, prior close) * (1 + sigma); lower = min(open, prior close) * (1 - sigma).
    lookback_days: int = 14
    band_multiplier: float = 1.0  # Scales sigma; the paper uses 1.0

    # Decisions are only made at checkpoints, every check_interval_minutes from first_check
    # through last_check (CT). Enter when price is outside the noise area; exit a long
    # below max(upper, VWAP) and a short above min(lower, VWAP). An exit can flip.
    check_interval_minutes: int = 30
    first_check_hour: int = 9
    first_check_minute: int = 0
    last_check_hour: int = 14
    last_check_minute: int = 30
    use_vwap_stop: bool = True
    direction: Optional[Literal["LONG", "SHORT"]] = None  # None trades both sides

    # Optional hard stop, checked on every tick (not part of the paper's rules)
    stop_loss_points: Optional[float] = None

    # Position sizing
    num_contracts: int = 1

    # Sessions (America/Chicago)
    rth_start_hour: int = 8
    rth_start_minute: int = 30
    rth_end_hour: int = 15
    rth_end_minute: int = 0
    flat_hour: int = 14
    flat_minute: int = 59

    # Data hygiene
    skip_dates: List[str] = []  # YYYYMMDD, e.g. continuous-contract roll days
    min_session_minutes: int = (
        300  # Shorter sessions (half days) are left out of the history
    )
    max_open_delay_minutes: int = (
        5  # The session's first trade must be this close to the open
    )
    max_prior_session_age_days: int = 5


class DailyReversalParams(BaseModel):
    tick_size: float
    tick_value: float
    kind: Literal["daily_reversal"] = "daily_reversal"
    precision: int = 2

    # Daily mean reversion on UTC-day bars, held for days (see strategies/docs/daily_reversal.md).
    # "ibs" (Pagonidis 2014): IBS = (close - low) / (high - low); long below ibs_long_below,
    # short above ibs_short_above, re-decided at every close (a one-day hold).
    # "rsi2" (Connors & Alvarez 2008): long when close > SMA(trend_sma) and RSI(2) <
    # rsi_long_below, exit when close > SMA(exit_sma); shorts mirror it.
    rule: Literal["ibs", "rsi2"]
    long_short: bool = True
    ibs_long_below: float = 0.2
    ibs_short_above: float = 0.8
    rsi_long_below: float = 10.0
    rsi_short_above: float = 90.0
    trend_sma: int = 200
    exit_sma: int = 5

    # Protective stop, stop_atr_multiple x ATR(atr_days) from the entry, checked on every tick
    stop_atr_multiple: float = 3.0
    atr_days: int = 20

    num_contracts: int = 1

    # Bars: weekend UTC dates and bars with less than min_volume_ratio x the median volume
    # of the last volume_lookback bars (holidays) are left out, as in the research
    min_volume_ratio: float = 0.2
    volume_lookback: int = 20

    # Completed bars are saved here and reloaded on start (seed with seed_daily_history.py).
    # Without it, history comes only from the seed candles.
    history_file: Optional[str] = None
    max_history_bars: int = 400

    # On start, replay the rules over the history and enter the position they hold now
    # (the farmer flattens on shutdown, so a restart would otherwise drop a multi-day trade)
    resume_on_start: bool = True


class DayTypeMonitorParams(BaseModel):
    kind: Literal["day_type_monitor"] = "day_type_monitor"
    precision: int = 2

    # Never trades: labels the RTH session so far and logs label changes, snapshots and a
    # daily summary. The labels describe the day so far; they are not predictions.
    #   trend up/down: trendness (|last - open| / range) >= trend_min_trendness
    #   range: trendness < range_max_trendness with few VWAP crosses
    #   chop: trendness < range_max_trendness and crosses_per_hour >= chop_crosses_per_hour
    #   mixed: in between
    min_minutes: int = 30  # "too early" before this
    trend_min_trendness: float = 0.6
    range_max_trendness: float = 0.35
    chop_crosses_per_hour: float = 4.0
    confirm_minutes: int = 5  # A new label must hold this long before it's logged
    # To leave its current label, trendness must clear a threshold by this much
    # (crosses_per_hour by 10x this), so values near a threshold don't flip the label
    hysteresis: float = 0.05
    snapshot_minutes: int = 30  # Log the state this often; 0 disables

    # range_vs_normal compares today's range with the average over this many full sessions
    lookback_days: int = 20
    min_session_minutes: int = 300  # Shorter sessions (half days) are left out

    # Sessions (America/Chicago)
    rth_start_hour: int = 8
    rth_start_minute: int = 30
    rth_end_hour: int = 15
    rth_end_minute: int = 0


StrategyParams = Union[
    StaticBounceParams,
    EmaMeanReversionParams,
    VwapMeanReversionParams,
    VwapMeanReversionLadderParams,
    OrbParams,
    StaticLevelBounceParams,
    StaticLevelBounceConfirmedExitParams,
    EmaMeanReversionConfirmedParams,
    VwapCascadeReversalParams,
    VwapDiagnosticParams,
    AbsorptionBounceParams,
    WickReversalParams,
    EmaBounceParams,
    PriorDayHlBounceParams,
    AbsorptionScannerParams,
    AbsorptionScannerWithDeltaParams,
    DeltaScannerParams,
    ExhaustionFadeParams,
    GapFillParams,
    NoiseAreaParams,
    DayTypeMonitorParams,
    DailyReversalParams,
]


class ContractRollParams(BaseModel):
    """
    How a historical ticker picks the active contract from a day of trades
    across several contract months (see tickers/roll.py ContractRoll). It
    starts on start_symbol and switches to the symbol leading cumulative
    volume once total volume reaches min_total_volume and the lead is at
    least abs_margin contracts or pct_margin of the current symbol's volume.
    """

    start_symbol: str
    pct_margin: float
    abs_margin: int
    min_total_volume: int


class CsvDataSource(BaseModel):
    """Daily Databento GLBX MDP3 trade files: {data_dir}/glbx-mdp3-{YYYYMMDD}.trades.csv"""

    kind: Literal["csv"] = "csv"
    data_dir: str
    # Trades of other symbols are ignored
    symbols: List[str]
    roll: ContractRollParams
    # Seconds to sleep between ticks, to watch a replay at human speed
    throttle: float = 0.0


class ProjectXDataSource(BaseModel):
    kind: Literal["projectx"] = "projectx"
    base_url: str
    market_hub_base_url: str
    username: str
    api_key: str
    contract_id: str


class RedisDataSource(BaseModel):
    kind: Literal["redis"] = "redis"
    redis_host: str = "localhost"
    redis_port: int = 6379
    contract_id: str


class QuestDbDataSource(BaseModel):
    """Historical trades stored in QuestDB by almanac, read back in CSV file order."""

    kind: Literal["questdb"] = "questdb"
    host: str = "localhost"
    pg_port: int = 8812
    user: str = "admin"
    password: str = "quest"
    table: str = "trades"
    # Almanac source tag: "databento" for the imported CSVs, "projectx" for live ticks
    source: str = "databento"
    # As in CsvDataSource. RTH data is stored as MNQ.v.0 and 24-hour data under
    # the real contracts, so the symbols pick the data set.
    symbols: List[str]
    roll: ContractRollParams
    throttle: float = 0.0


# Replayed trades: what historical tickers and aggregators read
HistoricalDataSource = Union[CsvDataSource, QuestDbDataSource]

DataSource = Union[
    CsvDataSource, ProjectXDataSource, RedisDataSource, QuestDbDataSource
]


class TickerParams(BaseModel):
    data_source: DataSource


class AggregationParams(BaseModel):
    data_source: DataSource
    lookback_days: int
    candle_length: int = 5
    unit: str = "minutes"


class ProjectXOrderManagerParams(BaseModel):
    enabled: bool = False
    kind: Literal["projectx"] = "projectx"
    base_url: str
    username: str
    api_key: str
    account_id: int
    contract_id: str
    redis_host: str = "localhost"
    redis_port: int = 6379


OrderManagerParams = Union[ProjectXOrderManagerParams]


class StrategyConfig(BaseModel):
    ticker_params: Optional[TickerParams] = None
    aggregation_params: Optional[AggregationParams] = None
    order_manager_params: Optional[OrderManagerParams] = None
    persist_across_files: bool = False
    # Backtests only: close any position still open when a day's file ends
    flatten_at_end_of_file: bool = False
    strategy_params: StrategyParams


class FarmerConfig(BaseModel):
    name: str
    strategy: StrategyConfig


class QueryConfig(BaseModel):
    name: str
    strategy: StrategyConfig


class BacktestConfig(BaseModel):
    name: str
    dates: Optional[List[str]] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    exclude_dates: Optional[List[str]] = None
    strategy: StrategyConfig

    def get_dates(self) -> List[str]:
        if self.dates:
            return self.dates

        if self.start_date and self.end_date:
            start = datetime.strptime(self.start_date, "%Y%m%d").date()
            end = datetime.strptime(self.end_date, "%Y%m%d").date()

            result = []
            d = start
            while d <= end:
                if (
                    d.weekday() != 5
                ):  # Skip Saturdays because futures markets are closed
                    result.append(d.strftime("%Y%m%d"))
                d += timedelta(days=1)
        else:
            raise ValueError(
                "BacktestConfig requires either 'dates' or both 'start_date' and 'end_date'"
            )

        if self.exclude_dates:
            exclude_set = set(self.exclude_dates)
            result = [d for d in result if d not in exclude_set]

        return result


class BacktestResult(BaseModel):
    pnl: float
    trades_file: str


class BacktestResponse(BaseModel):
    backtest_name: str
    total_pnl: float
    results: List[BacktestResult]


# Coach


class CoachAccountType(BaseModel):
    """An account type you trade and the most you trade on it."""

    name: str  # e.g. "25k PA"
    max_micros: int  # 10 micros = 1 mini


class CoachSizing(BaseModel):
    """
    General sizing hints only: the coach doesn't track balances. A zone trade starts
    with start_micros and scales in up to a total that shrinks when volatility (ATR
    against its median) is high.
    """

    accounts: List[CoachAccountType] = []
    start_micros: int = 1
    # ATR / its median at or above size_down_above: size down; at or below
    # size_up_below: normal-to-quiet conditions, full size is fine
    size_down_above: float = 1.3
    size_up_below: float = 0.8


class CoachNoiseParams(BaseModel):
    """Where price is against the noise area, from the noise_area farmer's config."""

    farmer: str = "mnq_noise_area"  # Its data source, seeding and params are used
    # A side change counts after this many consecutive minute closes on the new side
    confirm_minutes: int = 1
    # Inside the band within this many points of an edge: "at the edge"
    edge_points: float = 10.0


class CoachSignalParams(BaseModel):
    """Farmer signals followed as setups."""

    farmers: List[str] = ["mnq_noise_area"]
    working_points: float = 20.0  # In its favor by this much: working
    stall_minutes: int = 15  # Not working after this long: stalling


class CoachVolatilityParams(BaseModel):
    """ATR of bar_minutes bars against its median at the same time of day."""

    bar_minutes: int = 5
    period: int = 14
    min_days: int = 5  # Days of history at a time of day before comparing


class CoachZoneParams(BaseModel):
    """Support/resistance zones from clusters of price reactions on several timeframes."""

    # Timeframe (minutes; 1440 = daily, by trade date) -> weight of its reactions
    timeframes: Dict[int, float] = {5: 1.0, 15: 2.0, 60: 4.0, 240: 8.0, 1440: 12.0}
    pivot_bars: int = 2  # A swing high/low beats this many bars on each side
    move_bars: int = 6  # Bars after a reaction over which its move away is measured
    atr_period: int = 14  # Per timeframe, for the move and the retest tolerance
    max_move_atr: float = 3.0  # Cap on a reaction's move away, in ATRs
    half_life_days: float = 7.0  # Recency decay of reaction weights
    sweep_bonus: float = 1.5  # Traded through a level and closed back
    retest_bonus: float = 1.5  # Broke a level, came back to it and held
    flip_bonus: float = 1.25  # The zone has both high and low reactions
    level_weight: float = 4.0  # Prior day high/low/close, overnight and opening range
    kernel_points: float = 6.0  # Price smoothing of the reaction density
    min_width: float = 10.0
    max_width: float = 50.0
    range_pct: float = 0.03  # Zones are looked for within this far of price
    # Only zones with a retest (a level broken, revisited and held) are reported:
    # the only kind that beat random bands in 2024, 2025 and 2026 (coach/eval_zones.py)
    require_retest: bool = True

    # The live tracker
    lookback_days: int = 30  # Candle history the zones are built from
    rebuild_minutes: int = 5
    zones_per_side: int = 3  # Nearest strong zones tracked below and above price
    approach_atr: float = 0.5  # "Approaching" within this many 5-minute ATRs
    approach_points: float = 10.0  # ... or this many points when there's no ATR yet
    # Held: this far beyond the near edge; failed: this far beyond the far edge
    # (the outcome the zones were tested on)
    target_points: float = 20.0


class CoachLevelParams(BaseModel):
    """Moving levels (untested): RTH VWAP bands and the 1-minute EMA in a trend."""

    vwap_bands: List[float] = [2.0, 3.0]  # Standard deviations
    vwap_min_minutes: int = 15  # After the open, before the bands mean anything
    ema_period: int = 200
    ema_trend_minutes: int = 30  # Closes all on one side of the EMA for this long
    ema_slope_minutes: int = 20  # ... with the EMA higher (lower) than this long ago
    ema_touch_points: float = 2.0
    rearm_points: float = 15.0  # Move away this far before the same level alerts again


AlertDelivery = Literal["speak", "notify", "off"]


class CoachAlertParams(BaseModel):
    # By alert type (e.g. "setup.stalling", "context.edge"), or by its group
    # ("setup", "context"); anything not listed uses default
    # (built-in defaults: zones.list and level alerts are notify)
    delivery: dict = {}
    default: AlertDelivery = "speak"


class CoachSettings(BaseModel):
    sizing: CoachSizing = CoachSizing()
    noise: CoachNoiseParams = CoachNoiseParams()
    signals: CoachSignalParams = CoachSignalParams()
    volatility: CoachVolatilityParams = CoachVolatilityParams()
    zones: CoachZoneParams = CoachZoneParams()
    levels: CoachLevelParams = CoachLevelParams()
    alerts: CoachAlertParams = CoachAlertParams()
