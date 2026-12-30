from datetime import datetime, timedelta, timezone
from typing import Any, List

import pandas as pd

from api.models import CoachAlertParams, CoachLevelParams, CoachZoneParams
from coach import (
    MinuteCandles,
    MovingLevels,
    Zone,
    ZoneTracker,
    build_zones,
    delivery_for,
)
from coach.alerts import Alert
from coach.zones import Reaction, timeframe_reactions
from core.types import Tick

SYM = "F.US.MNQ"
# Wednesday 2026-06-10, 08:30 CT = 13:30 UTC
OPEN = datetime(2026, 6, 10, 13, 30, tzinfo=timezone.utc)


def tick(minute: float, price: float, size: int = 1) -> Tick:
    return Tick(
        t=OPEN + timedelta(minutes=minute), price=price, size=size, side="B", symbol=SYM
    )


def feed(target: Any, points: List[tuple]) -> List[Alert]:
    alerts: List[Alert] = []
    for minute, price in points:
        alerts += target.on_tick(tick(minute, price))
    return alerts


def types(alerts: List[Alert]) -> List[str]:
    return [a.type for a in alerts]


def bars(rows: List[tuple]) -> pd.DataFrame:
    t = [OPEN + timedelta(minutes=5 * i) for i in range(len(rows))]
    df = pd.DataFrame(rows, columns=["h", "l", "c"])
    df["o"] = df["c"]
    df["v"] = 1
    df["t"] = pd.to_datetime(t, utc=True)
    return df


# A swing high at 110 (bar 3), then bar 7 tests it
BEFORE = [(104, 100, 103), (106, 102, 105), (108, 104, 107), (110, 106, 107)]
BEFORE += [(107, 103, 104), (106, 102, 103), (108, 104, 107)]


def test_breakout_then_retest_is_a_retest_reaction() -> None:
    rows = BEFORE + [
        (115, 107, 113),  # Breaks out, closes above
        (116, 111, 115),
        (113, 109.5, 111),  # Back to 110, holds
        (118, 111, 117),
        (119, 115, 118),
    ]
    now = OPEN + timedelta(hours=2)
    out = timeframe_reactions(bars(rows), 5, 1.0, now, CoachZoneParams())
    retests = [r for r in out if r.source == "retest"]
    assert [(r.price, r.kind) for r in retests] == [(110.0, "low")]
    assert not [r for r in out if r.source == "sweep"]


def test_trading_through_and_closing_back_is_a_sweep() -> None:
    rows = BEFORE + [(112, 107, 109), (109, 104, 105), (108, 103, 104)]
    now = OPEN + timedelta(hours=2)
    out = timeframe_reactions(bars(rows), 5, 1.0, now, CoachZoneParams())
    sweeps = [r for r in out if r.source == "sweep"]
    assert [(r.price, r.depth) for r in sweeps] == [(110.0, 2.0)]
    assert not [r for r in out if r.source == "retest"]


def test_only_zones_with_a_retest_are_reported() -> None:
    def r(price: float, source: str, weight: float) -> Reaction:
        return Reaction(price, OPEN, "low", 60, source, weight)

    reactions = [r(24900, "pivot", 5.0), r(25100, "retest", 2.0), r(25101, "pivot", 1)]
    every = build_zones(reactions, 25000.0, CoachZoneParams(require_retest=False))
    kept = build_zones(reactions, 25000.0, CoachZoneParams())
    assert len(every) == 2
    assert len(kept) == 1 and kept[0].low <= 25100 <= kept[0].high and kept[0].retest
    assert "1h retest" in kept[0].describe()


def test_minute_candles_close_and_replace_the_seed_minute() -> None:
    seed = [{"t": OPEN.isoformat(), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
    candles = MinuteCandles(seed, keep_days=30)
    assert candles.on_tick(tick(0.1, 5.0)) is None
    assert candles.on_tick(tick(0.5, 7.0)) is None
    closed = candles.on_tick(tick(1.0, 6.0))
    assert closed is not None and closed[0] == OPEN and closed[1:5] == (5, 7, 5, 7)
    df = candles.frame()
    assert len(df) == 1 and df["h"].iloc[0] == 7  # The live minute replaced the seed's


# Zone tracker

SUPPORT = Zone(100.0, 110.0, 10.0, [Reaction(105, OPEN, "low", 60, "retest", 10.0)])
RESISTANCE = Zone(150.0, 160.0, 8.0, [Reaction(155, OPEN, "high", 60, "retest", 8.0)])


def tracker() -> ZoneTracker:
    return ZoneTracker(
        CoachZoneParams(),
        MinuteCandles([], keep_days=30),
        build=lambda df, now, p: [SUPPORT, RESISTANCE],
    )


def test_zone_swept_reclaimed_and_held() -> None:
    tr = tracker()
    alerts = feed(
        tr,
        [
            (0, 130),
            (1, 130),  # Closes the first RTH minute: zones built
            (2, 118),  # 8 points from the support's near edge
            (3, 109),  # In the zone
            (3.5, 98),  # Through the far edge
            (4, 101),  # Minute 3 closed at 98: not reclaimed
            (5, 101),  # Minute 4 closed at 101, inside: reclaimed
            (6, 131),  # 20 points above the near edge
        ],
    )
    assert types(alerts) == [
        "zones.list",
        "zone.approaching",
        "zone.entered",
        "zone.swept",
        "zone.reclaimed",
        "zone.held",
    ]
    assert "Support: 100.00-110.00" in alerts[0].text
    assert alerts[2].data["direction"] == "LONG"
    assert alerts[4].data["swept"] == 2.0
    assert "even odds" in alerts[4].text


def test_zone_failed_and_followed_once_a_day() -> None:
    tr = tracker()
    alerts = feed(tr, [(0, 130), (1, 130), (2, 109), (2.5, 89), (2.8, 79)])
    assert types(alerts)[-3:] == ["zone.entered", "zone.swept", "zone.failed"]
    # Back to the zone later the same day: not followed again
    alerts = feed(tr, [(10, 130), (16, 130), (17, 109), (18, 79)])
    assert not [a for a in alerts if a.type.startswith("zone.")]


def test_a_rebuilt_zone_keeps_its_statuses() -> None:
    tr = tracker()
    alerts = feed(tr, [(0, 130), (1, 130), (2, 118), (3, 125), (7, 118), (8, 118)])
    # Rebuilt at 08:36 (the same zones): approaching isn't said twice
    assert types(alerts) == ["zones.list", "zone.approaching"]


def test_zones_list_marks_new_zones() -> None:
    built = [SUPPORT, RESISTANCE]
    tr = ZoneTracker(
        CoachZoneParams(),
        MinuteCandles([], keep_days=30),
        build=lambda df, now, p: list(built),
    )
    first = feed(tr, [(0, 130), (1, 130)])
    assert [z["new"] for z in first[0].data["support"]] == [True]
    assert [z["new"] for z in first[0].data["resistance"]] == [True]
    built.append(Zone(80.0, 90.0, 9.0, [Reaction(85, OPEN, "low", 60, "retest", 9.0)]))
    later = [a for a in feed(tr, [(5, 130), (6, 130)]) if a.type == "zones.list"]
    assert [(z["low"], z["new"]) for z in later[0].data["support"]] == [
        (100.0, False),
        (80.0, True),
    ]


def test_resistance_is_a_short_zone() -> None:
    tr = tracker()
    alerts = feed(tr, [(0, 130), (1, 130), (2, 151)])
    assert types(alerts) == ["zones.list", "zone.entered"]
    assert alerts[1].data["direction"] == "SHORT"
    assert "resistance 150.00-160.00" in alerts[1].text


def test_zones_reset_outside_rth() -> None:
    tr = tracker()
    feed(tr, [(0, 130), (1, 130)])
    assert tr.setups
    feed(tr, [(390, 130), (391, 130)])  # 15:00 CT on
    assert not tr.setups and not tr.zones


# Moving levels


def test_vwap_band_after_the_first_minutes() -> None:
    levels = MovingLevels(CoachLevelParams(), [])
    early = [(m / 2, 100.0 + (m % 2) * 2) for m in range(10)]
    assert not feed(levels, early + [(5.5, 110.0)])  # Too early in the session
    later = [(6 + m / 2, 100.0 + (m % 2) * 2) for m in range(30)]
    alerts = feed(levels, later + [(21.0, 108.0)])
    assert alerts and alerts[0].type == "level.vwap_band"
    assert "VWAP +2 sigma" in alerts[0].text and "Untested" in alerts[0].text
    # Not again until price is back inside 1 sigma
    assert not [a for a in feed(levels, [(21.5, 108.0)]) if "+2" in a.text]


def test_ema_pullback_in_an_uptrend() -> None:
    params = CoachLevelParams(ema_period=5, ema_trend_minutes=5, ema_slope_minutes=3)
    seed = [
        {"t": (OPEN - timedelta(minutes=10 - i)).isoformat(), "c": 90.0 + i}
        for i in range(10)
    ]
    for c in seed:
        c.update(o=c["c"], h=c["c"], l=c["c"], v=1)
    levels = MovingLevels(params, seed)
    rising = [(m, 100.0 + 2 * m) for m in range(12)]  # Closes above a rising EMA
    assert not [a for a in feed(levels, rising) if a.type == "level.ema_pullback"]
    assert levels.ema is not None
    alerts = feed(levels, [(12.5, levels.ema.value + 1)])
    assert types(alerts) == ["level.ema_pullback"]
    assert alerts[0].data["trend"] == "up"


def test_zones_list_and_levels_default_to_notify() -> None:
    params = CoachAlertParams()
    assert delivery_for(params, "zones.list") == "notify"
    assert delivery_for(params, "level.vwap_band") == "notify"
    assert delivery_for(params, "zone.swept") == "speak"
    custom = CoachAlertParams(delivery={"level": "speak", "zones": "off"})
    assert delivery_for(custom, "level.ema_pullback") == "speak"
    assert delivery_for(custom, "zones.list") == "off"
