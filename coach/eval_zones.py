"""
Do the coach's zones hold more often than any other band of prices?

For each trade date: build zones from the lookback days of 1-minute candles before
the 8:30 CT open. Then, for each zone price touches during RTH, check whether price
bounced `target` points away from the near edge before trading `target` points
through the far edge. Random control bands, with the same width and side and a similar
distance from the opening price but overlapping no zone, get the same test. Zones
only help if they bounce more often than the controls.

Candles come from a Parquet file of 1-minute candles (t, o, h, l, c, v), e.g. from
QuestDB with SAMPLE BY 1m.

    python -m coach.eval_zones --candles data/zone_eval/mnq_1m_2024_2025.parquet \
        --year 2025
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from api.models import CoachZoneParams
from core.session import CHICAGO

from .zones import RTH_CLOSE, RTH_OPEN, Zone, current_price, zones_at


@dataclass
class Touch:
    day: str
    kind: str  # zone or control
    side: str  # support or resistance
    width: float
    distance: float  # From the opening price to the near edge
    score: float
    rank: int  # Strength rank among the day's zones on its side (0 = strongest)
    minute: int  # Minutes after the open of the first touch
    outcome: str  # bounce, break or neither
    # The zone's evidence; a control carries its zone's, so subsets stay matched
    flip: bool = False
    sweep: bool = False
    retest: bool = False
    level: bool = False
    max_tf: int = 0  # Longest timeframe with a reaction in the zone
    swept: float = 0.0  # How far past the far edge price went before the outcome
    reclaimed: bool = False  # After a sweep, a 1-minute close back inside the zone


def first_touch_outcome(
    bars: pd.DataFrame, low: float, high: float, support: bool, target: float
) -> Optional[tuple[int, str, float, bool]]:
    """(index of the first touch, outcome, how far past the far edge price went
    before the outcome, whether a close came back inside the zone after that sweep)
    or None if price never reached the band."""
    h, lo, c = bars["h"].to_numpy(), bars["l"].to_numpy(), bars["c"].to_numpy()
    touched = np.flatnonzero(lo <= high) if support else np.flatnonzero(h >= low)
    if not len(touched):
        return None
    i = int(touched[0])
    win, lose = (
        (high + target, low - target) if support else (low - target, high + target)
    )
    # On the touch bar only the break side counts: the bar came from beyond the near
    # edge, so its far extreme may have printed before the touch
    if (support and lo[i] <= lose) or (not support and h[i] >= lose):
        return i, "break", 0.0, False
    far = low if support else high
    swept, reclaimed = 0.0, False
    for j in range(i, len(bars)):
        if j > i:
            hit_win = h[j] >= win if support else lo[j] <= win
            hit_lose = lo[j] <= lose if support else h[j] >= lose
            if hit_win and hit_lose:
                return i, "neither", swept, reclaimed  # Can't tell which came first
            if hit_win:
                return i, "bounce", swept, reclaimed
            if hit_lose:
                return i, "break", swept, reclaimed
        swept = max(swept, (far - lo[j]) if support else (h[j] - far))
        inside = c[j] >= far if support else c[j] <= far
        if (
            swept > 0
            and inside
            and ((far - lo[j]) if support else (h[j] - far)) < swept
        ):
            reclaimed = True
    return i, "neither", swept, reclaimed


def controls_for(
    zone: Zone,
    support: bool,
    open_price: float,
    zones: List[Zone],
    n: int,
    rng: np.random.Generator,
) -> List[tuple[float, float]]:
    width = zone.high - zone.low
    distance = open_price - zone.high if support else zone.low - open_price
    out: List[tuple[float, float]] = []
    for _ in range(50 * n):
        d = distance * rng.uniform(0.5, 1.5)
        low, high = (
            (open_price - d - width, open_price - d)
            if support
            else (
                open_price + d,
                open_price + d + width,
            )
        )
        if any(z.low <= high and low <= z.high for z in zones):
            continue
        if any(c[0] <= high and low <= c[1] for c in out):
            continue
        out.append((low, high))
        if len(out) == n:
            break
    return out


def evaluate_day(
    df: pd.DataFrame,
    day: pd.Timestamp,
    p: CoachZoneParams,
    lookback_days: int,
    target: float,
    controls: int,
    rng: np.random.Generator,
) -> List[Touch]:
    open_t = datetime.combine(day.date(), RTH_OPEN, tzinfo=CHICAGO)
    close_t = datetime.combine(day.date(), RTH_CLOSE, tzinfo=CHICAGO)
    hist = df[(df["t"] >= open_t - timedelta(days=lookback_days)) & (df["t"] < open_t)]
    rth = df[(df["t"] >= open_t) & (df["t"] < close_t)].reset_index(drop=True)
    price = current_price(hist, open_t)
    if price is None or len(rth) < 60:
        return []
    zones = zones_at(hist, open_t, p)
    out: List[Touch] = []
    for support in (True, False):
        side = [z for z in zones if (z.high < price if support else z.low > price)]
        for rank, zone in enumerate(side):  # zones come strongest first
            bands = [(zone.low, zone.high, "zone")] + [
                (lo, hi, "control")
                for lo, hi in controls_for(zone, support, price, zones, controls, rng)
            ]
            for lo, hi, kind in bands:
                result = first_touch_outcome(rth, lo, hi, support, target)
                if result is None:
                    continue
                minute, outcome, swept, reclaimed = result
                out.append(
                    Touch(
                        str(day.date()),
                        kind,
                        "support" if support else "resistance",
                        hi - lo,
                        price - hi if support else lo - price,
                        zone.score,
                        rank,
                        minute,
                        outcome,
                        swept=swept,
                        reclaimed=reclaimed,
                        flip=zone.flip,
                        sweep=any(r.source == "sweep" for r in zone.reactions),
                        retest=zone.retest,
                        level=any(r.timeframe == 0 for r in zone.reactions),
                        max_tf=max((r.timeframe for r in zone.reactions), default=0),
                    )
                )
    return out


def bounce_rate(t: pd.DataFrame) -> float:
    decided = t[t["outcome"] != "neither"]
    return float((decided["outcome"] == "bounce").mean()) if len(decided) else np.nan


def bootstrap_diff(t: pd.DataFrame, rng: np.random.Generator, n: int = 1000):
    """Zone minus control bounce rate, resampling whole days; (diff, 5%, 95%)."""
    decided = t[t["outcome"] != "neither"].copy()
    decided["b"] = (decided["outcome"] == "bounce").astype(float)
    by_day: Dict[str, Dict[str, np.ndarray]] = {}
    for (day, kind), g in decided.groupby(["day", "kind"]):
        by_day.setdefault(str(day), {})[str(kind)] = g["b"].to_numpy()
    days = list(by_day)

    def diff(sample: List[str]) -> float:
        z = np.concatenate([by_day[d].get("zone", np.array([])) for d in sample])
        c = np.concatenate([by_day[d].get("control", np.array([])) for d in sample])
        return float(z.mean() - c.mean()) if len(z) and len(c) else np.nan

    stats = [diff(list(rng.choice(days, len(days)))) for _ in range(n)]
    return diff(days), np.nanpercentile(stats, 5), np.nanpercentile(stats, 95)


def report(t: pd.DataFrame, rng: np.random.Generator) -> None:
    def line(label: str, sub: pd.DataFrame) -> None:
        z, c = sub[sub["kind"] == "zone"], sub[sub["kind"] == "control"]
        print(
            f"{label:<28} zones {bounce_rate(z):6.1%} (n={len(z):5d})   "
            f"controls {bounce_rate(c):6.1%} (n={len(c):5d})"
        )

    days = t["day"].nunique()
    print(f"{days} days with touches\n")
    line("all", t)
    d, lo, hi = bootstrap_diff(t, rng)
    print(f"{'':28} zone - control {d:+.1%}  (90% CI {lo:+.1%} to {hi:+.1%})\n")
    for side in ("support", "resistance"):
        line(side, t[t["side"] == side])
    print()
    for rank in (0, 1, 2):
        line(f"rank {rank} on its side", t[t["rank"] == rank])
    line("rank 3+", t[t["rank"] >= 3])
    print()
    zones = t[t["kind"] == "zone"]
    if len(zones) >= 30:
        cuts = zones["score"].quantile([1 / 3, 2 / 3]).to_numpy()
        for label, mask in (
            ("score low third", t["score"] <= cuts[0]),
            ("score middle third", (t["score"] > cuts[0]) & (t["score"] <= cuts[1])),
            ("score top third", t["score"] > cuts[1]),
        ):
            line(label, t[mask])
    print()
    for label, mask in (
        ("first touch in 1st hour", t["minute"] < 60),
        ("first touch later", t["minute"] >= 60),
    ):
        line(label, t[mask])
    print()
    for col in ("flip", "sweep", "retest", "level"):
        line(f"{col}: yes", t[t[col]])
        line(f"{col}: no", t[~t[col]])
    for tf in sorted(t["max_tf"].unique()):
        line(f"longest timeframe {tf}m", t[t["max_tf"] == tf])
    for lo, hi in ((0, 20), (20, 35), (35, 51)):
        line(f"width {lo}-{hi}", t[(t["width"] >= lo) & (t["width"] < hi)])
    undecided = (t["outcome"] == "neither").mean()
    print(f"\nneither (no bounce or break by the close, or same bar): {undecided:.1%}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--candles", required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--lookback-days", type=int, default=30)
    parser.add_argument("--target", type=float, default=20.0)
    parser.add_argument("--controls", type=int, default=5)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", help="Write every touch to this CSV")
    args = parser.parse_args()

    df = pd.read_parquet(args.candles)
    df["t"] = pd.to_datetime(df["t"], utc=True)
    local_days = df["t"].dt.tz_convert(CHICAGO).dt.normalize().drop_duplicates()
    days = [d for d in local_days if d.year == args.year]
    first = df["t"].min() + timedelta(days=args.lookback_days)
    days = [d for d in days if d >= first]

    rng = np.random.default_rng(args.seed)
    # Every zone, so zones without a retest can be compared too
    params = CoachZoneParams(require_retest=False)
    touches: List[Touch] = []
    for day in days:
        touches += evaluate_day(
            df, day, params, args.lookback_days, args.target, args.controls, rng
        )
    t = pd.DataFrame([vars(x) for x in touches])
    if args.out:
        t.to_csv(args.out, index=False)
    print(f"{args.year}: target {args.target} pts, {args.controls} controls per zone")
    report(t, rng)


if __name__ == "__main__":
    main()
