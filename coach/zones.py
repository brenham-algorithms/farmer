"""
Support/resistance zones: price ranges where price action has reacted, again and again.

Evidence (each a Reaction, weighted by its timeframe, how far price moved away
afterwards and how recent it is):
  - swing highs and lows on 5m, 15m, 1h, 4h and daily bars;
  - sweeps (failed breakouts): a bar traded through a swing level and closed back;
  - retests: price broke a swing level, came back to it and held, so old resistance
    became support or the reverse;
  - session levels: prior day high/low/close, overnight high/low, opening range.
Reactions are smoothed into a density over price; a zone is a peak of that density, no
narrower than min_width and no wider than max_width. Zones holding both high and low
reactions (a flip) get a bonus.

Everything is built from 1-minute candles (a DataFrame with t, o, h, l, c, v, t in
UTC), using only candles before `now`, so it can be replayed day by day.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from api.models import CoachZoneParams
from core.session import CHICAGO

RTH_OPEN = time(8, 30)
RTH_CLOSE = time(15, 0)
OPENING_RANGE_MINUTES = 15


@dataclass
class Reaction:
    price: float
    t: datetime
    kind: str  # high (price turned down from here) or low (turned up)
    timeframe: int  # Minutes; 0 for session levels
    source: str  # pivot, sweep, retest or a session level's name
    weight: float
    depth: float = 0.0  # How far a sweep traded through the level


@dataclass
class Zone:
    low: float
    high: float
    score: float
    reactions: List[Reaction] = field(default_factory=list)

    @property
    def mid(self) -> float:
        return (self.low + self.high) / 2

    @property
    def retest(self) -> bool:
        return any(r.source == "retest" for r in self.reactions)

    @property
    def flip(self) -> bool:
        kinds = {r.kind for r in self.reactions if r.timeframe}
        return {"high", "low"} <= kinds

    def reasons(self, limit: int = 4) -> List[str]:
        """The strongest evidence, in words: '1h low 12/22', 'swept 12/23 (14 pts)'."""
        out: List[str] = []
        if self.flip:
            out.append("flip")
        for r in sorted(self.reactions, key=lambda r: r.weight, reverse=True):
            day = r.t.astimezone(CHICAGO).strftime("%m/%d")
            if r.source == "pivot":
                text = f"{_tf_name(r.timeframe)} {r.kind} {day}"
            elif r.source == "sweep":
                text = f"{_tf_name(r.timeframe)} sweep {day} ({r.depth:.0f} pts)"
            elif r.source == "retest":
                text = f"{_tf_name(r.timeframe)} retest {day}"
            else:
                text = r.source.replace("_", " ")
            if text not in out:
                out.append(text)
            if len(out) >= limit:
                break
        return out

    def describe(self) -> str:
        return f"{self.low:.2f}-{self.high:.2f} ({', '.join(self.reasons())})"


def _tf_name(minutes: int) -> str:
    if minutes >= 1440:
        return "daily"
    if minutes >= 60:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def candles_frame(candles: List[Dict]) -> pd.DataFrame:
    """Candle dicts (t, o, h, l, c, v) as the DataFrame the builder takes."""
    df = pd.DataFrame(candles, columns=["t", "o", "h", "l", "c", "v"])
    df["t"] = pd.to_datetime(df["t"], utc=True)
    return df.sort_values("t").reset_index(drop=True)


def resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Bars of `minutes` from 1-minute candles; 1440 groups by CME trade date."""
    agg: Dict[str, Any] = dict(
        o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last")
    )
    agg["v"] = ("v", "sum")
    if minutes >= 1440:
        # Trade date: a session opening at 17:00 CT belongs to the next day
        local = df["t"].dt.tz_convert(CHICAGO) + pd.Timedelta(hours=7)
        bars = df.groupby(local.dt.date).agg(t=("t", "first"), **agg)
    else:
        bars = df.set_index("t").resample(f"{minutes}min", label="left").agg(**agg)
        bars["t"] = bars.index
    return bars.dropna(subset=["o"]).reset_index(drop=True)


def _atr(bars: pd.DataFrame, period: int) -> np.ndarray:
    prev_close = bars["c"].shift(1)
    ranges = [
        bars["h"] - bars["l"],
        (bars["h"] - prev_close).abs(),
        (bars["l"] - prev_close).abs(),
    ]
    # skipna=False: the first bar has no prior close (as tested)
    tr = pd.concat(ranges, axis=1).max(axis=1, skipna=False)
    return tr.rolling(period, min_periods=1).mean().to_numpy()


def _recency(t: datetime, now: datetime, half_life_days: float) -> float:
    age_days = max((now - t).total_seconds(), 0.0) / 86400
    return float(0.5 ** (age_days / half_life_days))


def _move(
    h: np.ndarray, low: np.ndarray, i: int, price: float, up: bool, bars: int
) -> float:
    """How far price moved away from `price` in the bars after i (up or down)."""
    window = slice(i + 1, i + 1 + bars)
    if up:
        return float(h[window].max() - price) if i + 1 < len(h) else 0.0
    return float(price - low[window].min()) if i + 1 < len(low) else 0.0


def timeframe_reactions(
    bars: pd.DataFrame, minutes: int, weight: float, now: datetime, p: CoachZoneParams
) -> List[Reaction]:
    """Swing highs/lows, the sweeps through them and their retests, on one timeframe."""
    n, k = len(bars), p.pivot_bars
    if n < 2 * k + 1:
        return []
    h, low, c = bars["h"].to_numpy(), bars["l"].to_numpy(), bars["c"].to_numpy()
    ts = [t.to_pydatetime() for t in bars["t"]]
    atr = _atr(bars, p.atr_period)
    win = 2 * k + 1
    is_high = h == bars["h"].rolling(win, center=True).max().to_numpy()
    is_low = low == bars["l"].rolling(win, center=True).min().to_numpy()

    out: List[Reaction] = []

    def add(price: float, i: int, kind: str, source: str, mult: float, depth=0.0):
        a = max(float(atr[i]), 1e-9)
        moved = _move(h, low, i, price, up=(kind == "low"), bars=p.move_bars)
        size = min(max(moved, 0.0) / a, p.max_move_atr)
        w = weight * mult * size * _recency(ts[i], now, p.half_life_days)
        if w > 0:
            out.append(Reaction(price, ts[i], kind, minutes, source, w, depth))

    for i in (np.flatnonzero(is_high[k : n - k]) + k).tolist():
        level = float(h[i])
        add(level, i, "high", "pivot", 1.0)
        later = np.flatnonzero(h[i + 1 :] > level)
        if not len(later):
            continue
        j = i + 1 + int(later[0])
        if c[j] <= level:  # Traded above and closed back below: a sweep
            add(level, j, "high", "sweep", p.sweep_bonus, float(h[j] - level))
            continue
        # Broke out: a later return to the level that holds makes it support
        back = np.flatnonzero(low[j + 1 :] <= level)
        if len(back):
            r = j + 1 + int(back[0])
            if c[r] >= level - 0.25 * atr[r]:
                add(level, r, "low", "retest", p.retest_bonus)

    for i in (np.flatnonzero(is_low[k : n - k]) + k).tolist():
        level = float(low[i])
        add(level, i, "low", "pivot", 1.0)
        later = np.flatnonzero(low[i + 1 :] < level)
        if not len(later):
            continue
        j = i + 1 + int(later[0])
        if c[j] >= level:
            add(level, j, "low", "sweep", p.sweep_bonus, float(level - low[j]))
            continue
        back = np.flatnonzero(h[j + 1 :] >= level)
        if len(back):
            r = j + 1 + int(back[0])
            if c[r] <= level + 0.25 * atr[r]:
                add(level, r, "high", "retest", p.retest_bonus)
    return out


def session_levels(df: pd.DataFrame, now: datetime) -> Dict[str, float]:
    """Prior RTH day high/low/close, overnight high/low and today's opening range (once
    it's complete), from the 1-minute candles before now."""
    local = df["t"].dt.tz_convert(CHICAGO)
    clock = local.dt.time
    rth = (clock >= RTH_OPEN) & (clock < RTH_CLOSE)
    now_local = now.astimezone(CHICAGO)
    today = now_local.date()
    levels: Dict[str, float] = {}

    prior = df[rth & (local.dt.date < today)]
    if len(prior):
        last_day = local[prior.index[-1]].date()
        day = prior[local[prior.index].dt.date == last_day]
        levels["prior_day_high"] = float(day["h"].max())
        levels["prior_day_low"] = float(day["l"].min())
        levels["prior_day_close"] = float(day["c"].iloc[-1])
        # Overnight: after the prior RTH close, before today's open
        close_t = day["t"].iloc[-1]
        open_t = datetime.combine(today, RTH_OPEN, tzinfo=CHICAGO)
        night = df[(df["t"] > close_t) & (df["t"] < open_t) & ~rth]
        if len(night):
            levels["overnight_high"] = float(night["h"].max())
            levels["overnight_low"] = float(night["l"].min())

    or_start = datetime.combine(today, RTH_OPEN, tzinfo=CHICAGO)
    or_end = or_start + timedelta(minutes=OPENING_RANGE_MINUTES)
    if now >= or_end:
        opening = df[(df["t"] >= or_start) & (df["t"] < or_end)]
        if len(opening):
            levels["opening_range_high"] = float(opening["h"].max())
            levels["opening_range_low"] = float(opening["l"].min())
    return levels


def find_reactions(
    df: pd.DataFrame, now: datetime, p: CoachZoneParams
) -> List[Reaction]:
    df = df[df["t"] < now]
    out: List[Reaction] = []
    for minutes, weight in sorted(p.timeframes.items()):
        bars = resample(df, minutes)
        if (
            minutes >= 1440
            and len(bars)
            and now < bars["t"].iloc[-1] + timedelta(days=1)
        ):
            bars = bars.iloc[:-1]  # Today's daily bar isn't finished
        out += timeframe_reactions(bars, minutes, weight, now, p)
    for name, price in session_levels(df, now).items():
        kind = "high" if name.endswith("high") else "low"
        out.append(Reaction(price, now, kind, 0, name, p.level_weight))
    return out


def build_zones(
    reactions: List[Reaction], price: float, p: CoachZoneParams
) -> List[Zone]:
    """Zones within range_pct of price, strongest first; they don't overlap."""
    lo, hi = price * (1 - p.range_pct), price * (1 + p.range_pct)
    near = [r for r in reactions if lo - p.max_width <= r.price <= hi + p.max_width]
    if not near:
        return []
    prices = np.array([r.price for r in near])
    weights = np.array([r.weight for r in near])
    grid = np.arange(lo, hi, 0.5)
    density = np.zeros_like(grid)
    for x, w in zip(prices, weights):
        density += w * np.exp(-0.5 * ((grid - x) / p.kernel_points) ** 2)

    # Peaks, strongest first; each claims the range where density stays above half
    peaks = [
        i
        for i in range(1, len(grid) - 1)
        if density[i] > 0
        and density[i] >= density[i - 1]
        and density[i] > density[i + 1]
    ]
    peaks.sort(key=lambda i: density[i], reverse=True)
    zones: List[Zone] = []
    for i in peaks:
        half = density[i] / 2
        a = i
        while a > 0 and density[a - 1] >= half:
            a -= 1
        b = i
        while b < len(grid) - 1 and density[b + 1] >= half:
            b += 1
        low, high = float(grid[a]), float(grid[b])
        # The zone's bounds come from where its reactions are, within the limits
        members = (prices >= low - 0.5) & (prices <= high + 0.5)
        if members.any():
            low = max(low, float(prices[members].min()))
            high = min(high, float(prices[members].max()))
        low, high = _limit_width(low, high, float(grid[i]), p)
        if any(z.low <= high and low <= z.high for z in zones):
            continue
        members = (prices >= low) & (prices <= high)
        members_list = [r for r, m in zip(near, members) if m]
        if not members_list:
            continue
        zone = Zone(low, high, float(weights[members].sum()), members_list)
        if zone.flip:
            zone.score *= p.flip_bonus
        zones.append(zone)
    if p.require_retest:
        # Dropped after clustering, so the zones kept are the same ones that were tested
        zones = [z for z in zones if z.retest]
    return sorted(zones, key=lambda z: z.score, reverse=True)


def _limit_width(
    low: float, high: float, peak: float, p: CoachZoneParams
) -> tuple[float, float]:
    if high - low > p.max_width:
        low = max(low, peak - p.max_width / 2)
        high = low + p.max_width
    if high - low < p.min_width:
        pad = (p.min_width - (high - low)) / 2
        low, high = low - pad, high + pad
    return low, high


def zones_near(
    zones: List[Zone], price: float, count: int = 3
) -> tuple[List[Zone], List[Zone]]:
    """The strongest `count` zones below price (support) and above (resistance), each
    nearest first."""
    below = [z for z in zones if z.high < price][:count]
    above = [z for z in zones if z.low > price][:count]
    return (
        sorted(below, key=lambda z: price - z.high),
        sorted(above, key=lambda z: z.low - price),
    )


def zones_at(df: pd.DataFrame, now: datetime, p: CoachZoneParams) -> List[Zone]:
    """All zones around the last price before now."""
    before = df[df["t"] < now]
    if not len(before):
        return []
    return build_zones(find_reactions(df, now, p), float(before["c"].iloc[-1]), p)


def current_price(df: pd.DataFrame, now: datetime) -> Optional[float]:
    before = df[df["t"] < now]
    return float(before["c"].iloc[-1]) if len(before) else None
