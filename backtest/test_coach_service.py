import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from api.models import (
    CoachAlertParams,
    CoachNoiseParams,
    CoachSettings,
    CoachSignalParams,
    CoachVolatilityParams,
    FarmerConfig,
    NoiseAreaParams,
)
from coach import (
    Alert,
    AlertSink,
    NoiseContext,
    SetupTracker,
    Volatility,
    delivery_for,
)
from coach.service import build_coach
from config import init_null_logger
from core.types import Tick
from strategies import NoiseArea
from strategies.noise_area import Bands
from tickers import parse_trade

LOG = init_null_logger("INFO")
SYM = "F.US.MNQ"
# Wednesday 2026-06-10, 08:30 CT = 13:30 UTC
OPEN = datetime(2026, 6, 10, 13, 30, tzinfo=timezone.utc)


def tick(minute: float, price: float, start: datetime = OPEN) -> Tick:
    return Tick(
        t=start + timedelta(minutes=minute), price=price, size=1, side="B", symbol=SYM
    )


class FakeBands:
    def __init__(self, upper: float = 101.0, lower: float = 99.0) -> None:
        self.bands: Optional[Bands] = Bands(upper, lower, 100.0, 0.01)
        self.ticks: List[Tick] = []
        self.reason: Optional[str] = None
        # Checkpoint number by the minute (after OPEN) it ends at
        self.checkpoints: Dict[int, int] = {}

    def update(self, tick: Tick) -> None:
        self.ticks.append(tick)

    def checkpoint_number(self, tick: Tick) -> Optional[int]:
        minute = int((tick.t - OPEN).total_seconds() // 60) + 1
        return self.checkpoints.get(minute)

    def current_bands(self, tick: Tick) -> Optional[Bands]:
        return self.bands

    def not_trading_reason(self, tick: Tick) -> Optional[str]:
        return self.reason


def feed(target: Any, prices: List[float], start_minute: int = 0) -> List[Alert]:
    """One tick per minute; each minute's close is judged when the next starts."""
    alerts: List[Alert] = []
    for i, p in enumerate(prices):
        alerts += target.on_tick(tick(start_minute + i, p))
    return alerts


def types(alerts: List[Alert]) -> List[str]:
    return [a.type for a in alerts]


# Noise context


def test_noise_context_sides_and_edges() -> None:
    ctx = NoiseContext(FakeBands(), CoachNoiseParams(edge_points=0.3), "MNQ")
    alerts = feed(ctx, [100.0, 100.2, 100.8, 101.5, 101.6, 100.5, 100.0])
    # 100.0 starts it inside; 100.8 is within 0.3 of the upper edge; 101.5 breaks
    # above; 100.5 is back inside (the last price is never closed)
    assert types(alerts) == [
        "context.start",
        "context.edge",
        "context.above",
        "context.inside",
    ]
    assert "both directions" in alerts[0].text
    assert "longs only" in alerts[2].text.lower()
    assert alerts[2].data["upper"] == 101.0


def test_noise_context_needs_confirmed_closes() -> None:
    ctx = NoiseContext(FakeBands(), CoachNoiseParams(confirm_minutes=2, edge_points=0))
    alerts = feed(ctx, [100.0, 101.5, 100.0, 101.5, 101.5, 100.0])
    assert types(alerts) == ["context.start", "context.above"]


def test_noise_context_resets_outside_rth() -> None:
    source = FakeBands()
    ctx = NoiseContext(source, CoachNoiseParams(edge_points=0))
    feed(ctx, [100.0, 100.0])
    assert ctx.state is not None
    source.bands = None
    feed(ctx, [100.0, 100.0], start_minute=2)
    assert ctx.state is None


def test_noise_context_announces_a_skip_once_a_day() -> None:
    source = FakeBands()
    source.bands, source.reason = None, "date is in skip_dates"
    ctx = NoiseContext(source, CoachNoiseParams(edge_points=0), "MNQ")
    alerts = feed(ctx, [100.0, 100.0, 100.0, 100.0])
    assert types(alerts) == ["context.skip"]
    assert alerts[0].text == "MNQ noise area not trading today: date is in skip_dates."
    assert alerts[0].data["reason"] == "date is in skip_dates"
    # The next day says it again
    next_day = OPEN + timedelta(days=1)
    alerts = []
    for i in range(3):
        alerts += ctx.on_tick(tick(i, 100.0, next_day))
    assert types(alerts) == ["context.skip"]


def test_noise_context_repeats_the_bands_at_checkpoints() -> None:
    source = FakeBands()
    source.checkpoints = {3: 1, 5: 2}
    ctx = NoiseContext(source, CoachNoiseParams(edge_points=0), "MNQ")
    alerts = feed(ctx, [100.0, 100.0, 100.5, 100.0, 101.5, 101.6])
    # The minute ending 8:33 closes at 100.5 (the first checkpoint); the one ending
    # 8:35 closes above the band (a side change, then the next checkpoint)
    assert types(alerts) == [
        "context.start",
        "context.checkpoint",
        "context.above",
        "context.bands",
    ]
    assert "widen through the day" in alerts[0].text
    first = alerts[1]
    assert first.text == (
        "MNQ noise area at the 8:33 checkpoint, the first the farmer trades: upper "
        "101.00, lower 99.00. Price 100.5 is inside: both directions."
    )
    assert first.speech == "First noise checkpoint. Price is inside: both directions."
    assert alerts[3].text == (
        "MNQ noise area at 8:35: upper 101.00, lower 99.00. Price 101.5 is above."
    )
    assert delivery_for(CoachAlertParams(), "context.checkpoint") == "speak"
    assert delivery_for(CoachAlertParams(), "context.bands") == "notify"


def test_noise_area_checkpoint_number() -> None:
    strategy = NoiseArea(LOG, [], NoiseAreaParams(tick_size=0.25, tick_value=0.5))
    # The first checkpoint is 9:00 CT: the minute 8:59-9:00, 30 minutes after OPEN
    assert strategy.checkpoint_number(tick(29.9, 100.0)) == 1
    assert strategy.checkpoint_number(tick(30.1, 100.0)) is None
    assert strategy.checkpoint_number(tick(59.5, 100.0)) == 2
    assert strategy.checkpoint_number(tick(-60.5, 100.0)) is None  # Before RTH


def test_noise_area_current_bands() -> None:
    strategy = NoiseArea(
        LOG, [], NoiseAreaParams(tick_size=0.25, tick_value=0.5, lookback_days=2)
    )
    for d in (date(2026, 6, 8), date(2026, 6, 9)):
        start = datetime(d.year, d.month, d.day, 13, 30, tzinfo=timezone.utc)
        for minute, price in ((0, 100.0), (15, 101.0), (389, 100.0)):
            strategy.update(tick(minute, price, start))
    strategy.update(tick(0, 100.0))
    bands = strategy.current_bands(tick(20, 100.0))
    assert bands is not None and bands.upper == pytest.approx(101.0)
    assert strategy.current_bands(tick(-60, 100.0)) is None  # Before RTH
    assert strategy.not_trading_reason(tick(20, 100.0)) is None
    assert strategy.not_trading_reason(tick(-60, 100.0)) is None


def test_noise_area_not_trading_reason() -> None:
    params = NoiseAreaParams(
        tick_size=0.25, tick_value=0.5, lookback_days=2, skip_dates=["2026-06-10"]
    )
    strategy = NoiseArea(LOG, [], params)
    for d in (date(2026, 6, 8), date(2026, 6, 9)):
        start = datetime(d.year, d.month, d.day, 13, 30, tzinfo=timezone.utc)
        for minute, price in ((0, 100.0), (15, 101.0), (389, 100.0)):
            strategy.update(tick(minute, price, start))
    strategy.update(tick(0, 100.0))
    assert strategy.current_bands(tick(20, 100.0)) is None
    assert strategy.not_trading_reason(tick(20, 100.0)) == "date is in skip_dates"


# Setups


def signal(direction: str = "LONG", entry: float = 101.5, minute: int = 0, **kw: Any):
    t = (OPEN + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")
    return {
        "type": "signal",
        "kind": "Signal",
        "farmer": "mnq_noise_area",
        "t": t,
        "direction": direction,
        "entry": entry,
        "size": 1,
        "symbol": SYM,
        "stop_target": kw.get("stop", 0.0),
        "profit_target": kw.get("target", 0.0),
    }


def close(direction: str, price: float, minute: int, pnl: float = 0.0):
    t = (OPEN + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")
    return {
        "type": "fill",
        "action": "close",
        "farmer": "mnq_noise_area",
        "t": t,
        "direction": direction,
        "price": price,
        "pnl": pnl,
    }


def tracker(**params: Any) -> SetupTracker:
    return SetupTracker(
        CoachSignalParams(**{"working_points": 1.0, "stall_minutes": 5, **params}),
        noise=None,
        noise_farmer="mnq_noise_area",
        hint=lambda t: "Normal volatility",
    )


def test_setup_called_working_and_done() -> None:
    tr = tracker()
    called = tr.on_event(signal())
    assert types(called) == ["setup.called"]
    assert "mnq_noise_area LONG setup at 101.5" in called[0].text
    assert "Normal volatility" in called[0].text

    alerts = feed(tr, [101.8, 102.6, 102.0])
    assert types(alerts) == ["setup.working"]
    assert alerts[0].data["points"] == pytest.approx(1.1)

    done = tr.on_event(close("LONG", 102.0, 3, pnl=1.0))
    assert types(done) == ["setup.done"] and "+0.50 points" in done[0].text
    assert tr.active == {}


def test_setup_stalls_and_fails_on_stop() -> None:
    tr = tracker()
    tr.on_event(signal(stop=100.5))
    alerts = feed(tr, [101.6, 101.7, 101.4, 101.5, 101.6, 101.5, 101.4, 100.4])
    assert types(alerts) == ["setup.stalling", "setup.failed"]
    assert "stop 100.5 traded" in alerts[1].text


def test_setup_target() -> None:
    tr = tracker(working_points=50)
    tr.on_event(signal(target=103.0))
    assert types(feed(tr, [102.0, 103.25])) == ["setup.target"]


def test_noise_setup_failing_back_inside_the_band() -> None:
    ctx = NoiseContext(FakeBands(), CoachNoiseParams(edge_points=0))
    tr = SetupTracker(
        CoachSignalParams(working_points=5), ctx, "mnq_noise_area", hint=None
    )
    tr.on_event(signal(entry=101.5))
    alerts: List[Alert] = []
    for i, p in enumerate([101.5, 101.6, 100.5, 100.4, 100.4]):
        t = tick(i, p)
        alerts += ctx.on_tick(t) + tr.on_tick(t)
    assert "setup.failing" in types(alerts)
    failing = [a for a in alerts if a.type == "setup.failing"][0]
    assert "back inside the noise area" in failing.text


def test_flip_closes_the_old_setup_not_the_new_one() -> None:
    tr = tracker()
    tr.on_event(signal("LONG", 101.5))
    # At a checkpoint the farmer exits the long and goes short: the short's signal
    # is journaled before the long's closing fill
    tr.on_event(signal("SHORT", 98.5, minute=30))
    done = tr.on_event(close("LONG", 98.5, 30))
    assert done[0].data["direction"] == "LONG"
    assert list(tr.active) == [("mnq_noise_area", "SHORT")]


def test_other_farmers_and_add_signals_are_ignored() -> None:
    tr = tracker()
    assert tr.on_event({**signal(), "farmer": "mnq_orb"}) == []
    assert tr.on_event({**signal(), "kind": "AddSignal"}) == []


# Alerts


def test_delivery_by_type_then_group_then_default() -> None:
    params = CoachAlertParams(
        delivery={"setup.stalling": "notify", "context": "off"}, default="speak"
    )
    assert delivery_for(params, "setup.stalling") == "notify"
    assert delivery_for(params, "context.edge") == "off"
    assert delivery_for(params, "setup.failed") == "speak"


def test_sink_publishes_and_journals(tmp_path: Path) -> None:
    sent: List[tuple] = []
    sink = AlertSink(
        CoachAlertParams(delivery={"context": "off"}),
        LOG,
        publisher=lambda c, m: sent.append((c, m)),
        alerts_dir=str(tmp_path),
    )
    sink.emit(Alert("setup.called", OPEN, "text", "speech"))
    sink.emit(Alert("context.edge", OPEN, "edge", "edge"))
    assert len(sent) == 1 and sent[0][0] == "coach:alerts"
    assert json.loads(sent[0][1])["delivery"] == "speak"
    lines = (tmp_path / "2026-06-10.jsonl").read_text().splitlines()
    assert [json.loads(line)["type"] for line in lines] == [
        "setup.called",
        "context.edge",
    ]
    assert json.loads(lines[0])["t"] == "2026-06-10T13:30:00Z"


# Volatility


def candles(days: int, bar_range: float) -> List[Dict[str, Any]]:
    out = []
    for d in range(days):
        start = OPEN + timedelta(days=d)
        for m in range(60):
            out.append(
                {
                    "t": start + timedelta(minutes=m),
                    "o": 100.0,
                    "h": 100.0 + bar_range / 2,
                    "l": 100.0 - bar_range / 2,
                    "c": 100.0,
                }
            )
    return out


def test_volatility_against_the_same_time_of_day() -> None:
    params = CoachVolatilityParams(bar_minutes=5, period=2, min_days=3)
    vol = Volatility(params, candles(4, 2.0))
    assert vol.now(OPEN + timedelta(days=3, minutes=30)) is not None
    # Not enough days yet at a time with no history
    assert vol.now(OPEN + timedelta(days=3, hours=5)) is None

    # Today: bars twice as wide
    today = OPEN + timedelta(days=4)
    for m in range(31):
        p = 100.0 + (2.0 if m % 2 else -2.0)
        vol.on_tick(
            Tick(t=today + timedelta(minutes=m), price=p, size=1, side="B", symbol=SYM)
        )
    now = vol.now(today + timedelta(minutes=30))
    assert now is not None
    atr, median = now
    # Wilder smoothing (period 2) is still converging from 2 toward 4
    assert median == pytest.approx(2.0) and 3.9 < atr < 4.0


# Wiring


def test_build_coach_end_to_end(tmp_path: Path) -> None:
    farmer = FarmerConfig.model_validate(
        {
            "name": "mnq_noise_area",
            "strategy": {
                "ticker_params": {
                    "data_source": {"kind": "redis", "contract_id": "CON.F.US.MNQ.H27"}
                },
                "strategy_params": {
                    "kind": "noise_area",
                    "tick_size": 0.25,
                    "tick_value": 0.5,
                    "lookback_days": 2,
                },
            },
        }
    )
    sent: List[str] = []
    coach = build_coach(
        CoachSettings(noise=CoachNoiseParams(edge_points=0)),
        [farmer],
        LOG,
        publisher=lambda c, m: sent.append(m),
        alerts_dir=str(tmp_path),
    )
    assert coach.noise.label == "MNQ"
    for d in (date(2026, 6, 8), date(2026, 6, 9)):
        start = datetime(d.year, d.month, d.day, 13, 30, tzinfo=timezone.utc)
        for minute, price in ((0, 100.0), (15, 101.0), (389, 100.0)):
            coach.on_tick(tick(minute, price, start))
    for minute, price in ((0, 100.0), (20, 100.0), (21, 100.0)):
        coach.on_tick(tick(minute, price))
    coach.on_event(signal(entry=101.5, minute=22))
    every = [json.loads(m) for m in sent]
    # The zone tracker lists zones each day (none here: too little history)
    assert "zones.list" in [a["type"] for a in every]
    alerts = [a for a in every if a["type"].split(".")[0] in ("context", "setup")]
    # The two warm-up sessions are fed live, not seeded, so they lack history
    assert [a["type"] for a in alerts] == [
        "context.skip",
        "context.skip",
        "context.start",
        "setup.called",
    ]
    assert [a["data"]["reason"] for a in alerts[:2]] == [
        "history has 0/2 sessions",
        "history has 1/2 sessions",
    ]


def test_build_coach_rejects_a_missing_farmer() -> None:
    with pytest.raises(ValueError, match="not in farmers"):
        build_coach(CoachSettings(), [], LOG)


def test_parse_trade() -> None:
    data = json.dumps(
        {
            "timestamp": "2026-06-10T13:30:00.5Z",
            "price": 21000.25,
            "volume": 2,
            "type": 0,
            "symbolId": SYM,
        }
    )
    t = parse_trade(data)
    assert t is not None and t.price == 21000.25 and t.side == "B"
    assert t.t == OPEN + timedelta(seconds=0.5)
    assert parse_trade(json.dumps({**json.loads(data), "type": 2})) is None
