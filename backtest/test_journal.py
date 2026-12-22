import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from core.journal import (
    Journal,
    JournalingHandler,
    _diff,
    _exit_price,
    _PositionSnapshot,
)
from core.session import CHICAGO, session_open
from core.types import Entry, Position, Tick
from tickers import TickerState

LOG = logging.getLogger("journal_test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False

# MNQ: $0.50 per 0.25 tick
TICK_SIZE, TICK_VALUE = 0.25, 0.50

# Monday 2026-11-23, 09:00 CT
T0 = datetime(2026, 11, 23, 9, 0, tzinfo=CHICAGO)


def tick(minute: float, price: float, start: datetime = T0) -> Tick:
    return Tick(
        t=(start + timedelta(minutes=minute)).astimezone(timezone.utc),
        price=price,
        size=1,
        side="B",
        symbol="MNQZ6",
    )


def read(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def scripted(
    steps: Dict[int, Callable[[Tick, TickerState], None]],
) -> Callable[[Tick, logging.Logger, TickerState], None]:
    """A handler that runs steps[n] on the nth tick (counting from 0)."""
    count = {"n": 0}

    def handler(tick: Tick, logger: logging.Logger, state: TickerState) -> None:
        step = steps.get(count["n"])
        if step:
            step(tick, state)
        count["n"] += 1

    return handler


def open_long(price: float, size: int = 1) -> Callable[[Tick, TickerState], None]:
    def step(tick: Tick, state: TickerState) -> None:
        state.position = Position(
            timestamp=tick.t,
            direction="LONG",
            entries=[Entry(price=price, size=size)],
            tick_size=TICK_SIZE,
            tick_value=TICK_VALUE,
        )

    return step


def open_short(price: float, size: int = 1) -> Callable[[Tick, TickerState], None]:
    def step(tick: Tick, state: TickerState) -> None:
        state.position = Position(
            timestamp=tick.t,
            direction="SHORT",
            entries=[Entry(price=price, size=size)],
            tick_size=TICK_SIZE,
            tick_value=TICK_VALUE,
        )

    return step


def add(price: float, size: int = 1) -> Callable[[Tick, TickerState], None]:
    def step(tick: Tick, state: TickerState) -> None:
        assert state.position is not None
        state.position.add(size, price)

    return step


def cut(price: float, size: int) -> Callable[[Tick, TickerState], None]:
    def step(tick: Tick, state: TickerState) -> None:
        assert state.position is not None
        state.total_pnl += state.position.cut(size, price)
        if not state.position.entries:
            state.position = None

    return step


def close(price: float) -> Callable[[Tick, TickerState], None]:
    def step(tick: Tick, state: TickerState) -> None:
        assert state.position is not None
        state.total_pnl += state.position.close(price)
        state.position = None

    return step


def run(
    tmp_path: Path,
    steps: Dict[int, Callable[[Tick, TickerState], None]],
    ticks: List[Tick],
    started: datetime = T0 - timedelta(days=2),
) -> tuple[JournalingHandler, TickerState]:
    journal = Journal(str(tmp_path), farmer="test_farmer")
    wrapper = JournalingHandler(scripted(steps), journal, now=lambda: started)
    state = TickerState(strategy=None)  # type: ignore[arg-type]
    for t in ticks:
        wrapper(t, LOG, state)
    return wrapper, state


def test_diff_add_and_partial_cut() -> None:
    assert _diff([(100.0, 1)], [(100.0, 1), (99.0, 2)]) == ([], [(99.0, 2)])
    assert _diff([(100.0, 1), (99.0, 2)], [(100.0, 1), (99.0, 1)]) == (
        [(99.0, 1)],
        [],
    )
    assert _diff([(100.0, 1), (99.0, 2)], [(100.0, 1)]) == ([(99.0, 2)], [])
    assert _diff([(100.0, 2)], []) == ([(100.0, 2)], [])


@pytest.mark.parametrize(
    "direction, removed, pnl, expected",
    [
        ("LONG", [(100.0, 1)], 20.0, 110.0),  # 10 points x $2
        ("LONG", [(100.0, 2)], -10.0, 97.5),
        ("SHORT", [(100.0, 1)], 20.0, 90.0),
        ("LONG", [(100.0, 1), (98.0, 1)], 0.0, 99.0),
        # An exit away from the tick grid, e.g. a stop at 1.5 x wick
        ("LONG", [(100.0, 1)], 2.66, 101.33),
    ],
)
def test_exit_price(direction: str, removed, pnl: float, expected: float) -> None:
    assert _exit_price(direction, removed, pnl, TICK_SIZE, TICK_VALUE) == pytest.approx(
        expected
    )


def test_round_trip_with_ladder(tmp_path: Path) -> None:
    steps = {
        1: open_long(100.0),
        2: add(98.0, 1),
        3: add(96.0, 2),
        4: cut(99.0, 2),  # LIFO: the 2 at 96
        5: cut(100.0, 1),  # the 1 at 98
        6: close(101.0),  # the 1 at 100
    }
    run(tmp_path, steps, [tick(i, 100.0) for i in range(8)])
    events = read(tmp_path / "2026-11-23.jsonl")
    fills = [e for e in events if e["type"] == "fill"]

    assert [
        (f["action"], f["size"], f["price"], f["position_after"]) for f in fills
    ] == [
        ("open", 1, 100.0, 1),
        ("add", 1, 98.0, 2),
        ("add", 2, 96.0, 4),
        ("cut", 2, 99.0, 2),
        ("cut", 1, 100.0, 1),
        ("close", 1, 101.0, 0),
    ]
    assert [f["pnl"] for f in fills[3:]] == [12.0, 4.0, 2.0]
    assert {f["trade_id"] for f in fills} == {1}
    assert all(e["trade_date"] == "2026-11-23" for e in events)
    assert all(e["farmer"] == "test_farmer" for e in events)

    (trade,) = [e for e in events if e["type"] == "trade"]
    assert trade["pnl"] == 18.0
    assert trade["max_contracts"] == 4
    assert trade["contracts_closed"] == 4
    assert trade["avg_entry"] == 97.5
    assert trade["duration_s"] == 300.0


def test_close_and_reverse_on_same_tick(tmp_path: Path) -> None:
    def reverse(t: Tick, state: TickerState) -> None:
        close(110.0)(t, state)
        open_short(110.0)(t, state)

    run(
        tmp_path,
        {0: open_long(100.0), 1: reverse, 2: close(105.0)},
        [tick(i, 100) for i in range(3)],
    )
    fills = [e for e in read(tmp_path / "2026-11-23.jsonl") if e["type"] == "fill"]
    assert [
        (f["action"], f["direction"], f["price"], f["pnl"], f["trade_id"])
        for f in fills
    ] == [
        ("open", "LONG", 100.0, None, 1),
        ("close", "LONG", 110.0, 20.0, 1),
        ("open", "SHORT", 110.0, None, 2),
        ("close", "SHORT", 105.0, 10.0, 2),
    ]


def test_session_summary_written_on_rollover(tmp_path: Path) -> None:
    steps = {
        0: open_long(100.0),
        1: close(95.0),
        2: open_long(95.0),
        3: close(100.0),
        4: open_long(100.0),
    }
    ticks = [tick(i, 100.0) for i in range(5)]
    # First tick of Tuesday's session (Monday 17:00 CT) triggers Monday's summary
    ticks.append(tick(0, 101.0, start=datetime(2026, 11, 23, 17, 0, tzinfo=CHICAGO)))
    run(tmp_path, steps, ticks)

    monday = read(tmp_path / "2026-11-23.jsonl")
    (summary,) = [e for e in monday if e["type"] == "session_summary"]
    assert summary["session_date"] == "2026-11-23"
    assert summary["started_mid_session"] is False
    assert summary["realized_pnl"] == 0.0
    assert summary["trades"] == 2
    assert (summary["wins"], summary["losses"]) == (1, 1)
    assert summary["max_drawdown"] == 10.0
    assert summary["contracts_closed"] == 2
    assert summary["ticks"] == 5
    assert summary["max_tick_gap_s"] == 60.0
    # The position opened on the last Monday tick is still open at the summary
    assert summary["open_position"]["direction"] == "LONG"
    assert summary["open_position"]["contracts"] == 1
    assert summary["open_position"]["trade_id"] == 3

    assert not (tmp_path / "2026-11-24.jsonl").exists() or all(
        e["type"] != "session_summary" for e in read(tmp_path / "2026-11-24.jsonl")
    )


def test_started_mid_session_and_stop(tmp_path: Path) -> None:
    started = T0 - timedelta(hours=1)  # after Sunday 17:00 CT
    wrapper, state = run(
        tmp_path,
        {0: open_short(100.0, 2)},
        [tick(0, 100.0), tick(1, 99.0)],
        started=started,
    )
    wrapper.start(strategy="test", params={"x": 1})
    wrapper.stop(state)

    events = read(tmp_path / "2026-11-23.jsonl")
    start = next(e for e in events if e["type"] == "start")
    assert start["params"] == {"x": 1}
    stop = next(e for e in events if e["type"] == "stop")
    assert stop["session_so_far"]["started_mid_session"] is True
    assert stop["open_position"] == {
        "direction": "SHORT",
        "contracts": 2,
        "avg_price": 100.0,
        "last_price": 99.0,
        "unrealized_pnl": 4.0,
        "trade_id": 1,
    }


def test_null_journal_and_handler_errors_dont_break_trading(tmp_path: Path) -> None:
    Journal.null().record("anything", T0, x=1)  # no-op

    journal = Journal(str(tmp_path / "j"))
    wrapper = JournalingHandler(scripted({0: open_long(100.0)}), journal)
    state = TickerState(strategy=None)  # type: ignore[arg-type]
    journal.record = None  # type: ignore[assignment,method-assign]
    wrapper(tick(0, 100.0), LOG, state)  # journaling fails, the handler still ran
    assert state.position is not None


def test_snapshot_holds_the_position_object() -> None:
    # The snapshot holds the Position itself, so a replacement is a new object even if
    # CPython would otherwise reuse the old one's address for it
    position = Position(
        timestamp=T0,
        direction="LONG",
        entries=[Entry(price=100.0, size=1)],
        tick_size=TICK_SIZE,
        tick_value=TICK_VALUE,
    )
    snap = _PositionSnapshot.of(position)
    assert snap is not None and snap.position is position


def test_failures_around_the_handler_dont_skip_it(tmp_path: Path) -> None:
    journal = Journal(str(tmp_path), farmer="test_farmer")
    calls: List[int] = []

    def handler(t: Tick, logger: logging.Logger, state: TickerState) -> None:
        calls.append(len(calls))

    wrapper = JournalingHandler(handler, journal, now=lambda: T0 - timedelta(days=2))
    state = TickerState(strategy=None)  # type: ignore[arg-type]
    wrapper(tick(0, 100.0), LOG, state)

    # The session_summary write at rollover fails: the handler still runs on that
    # tick, and the new session is started so the write isn't retried every tick
    record = journal.record

    def failing(type: str, *args: Any, **kwargs: Any) -> None:
        if type == "session_summary":
            raise OSError("disk full")
        record(type, *args, **kwargs)

    journal.record = failing  # type: ignore[method-assign]
    tuesday = datetime(2026, 11, 23, 17, 0, tzinfo=CHICAGO)
    wrapper(tick(0, 100.0, start=tuesday), LOG, state)
    wrapper(tick(1, 100.0, start=tuesday), LOG, state)
    assert calls == [0, 1, 2]
    assert wrapper.session is not None
    assert wrapper.session.trade_date == date(2026, 11, 24)
    assert wrapper.session.ticks == 2

    # Anything else failing before the handler: the handler still runs
    wrapper.session = None
    wrapper._roll = None  # type: ignore[assignment,method-assign]
    wrapper(tick(2, 100.0, start=tuesday), LOG, state)
    assert calls == [0, 1, 2, 3]


def test_nan_written_as_null(tmp_path: Path) -> None:
    Journal(str(tmp_path)).record(
        "x", T0, value=float("nan"), nested={"v": float("inf")}
    )
    (event,) = read(tmp_path / "2026-11-23.jsonl")
    assert event["value"] is None and event["nested"]["v"] is None


def test_session_open() -> None:
    assert session_open(date(2026, 11, 23)) == datetime(
        2026, 11, 22, 17, 0, tzinfo=CHICAGO
    )


class FakePublisher:
    def __init__(self, fail: bool = False) -> None:
        self.messages: List[tuple] = []
        self.fail = fail

    def __call__(self, channel: str, message: str) -> int:
        if self.fail:
            raise ConnectionError("redis down")
        self.messages.append((channel, message))
        return 1


def test_publisher_gets_same_json_as_file(tmp_path: Path) -> None:
    pub = FakePublisher()
    journal = Journal(str(tmp_path), farmer="mnq_x", publisher=pub, logger=LOG)
    journal.record("start", T0, strategy="noise_area")
    journal.record("custom", T0 + timedelta(minutes=1), value=float("nan"))

    lines = (tmp_path / "2026-11-23.jsonl").read_text().splitlines()
    assert [m for _, m in pub.messages] == lines
    assert {c for c, _ in pub.messages} == {"farmer:events:mnq_x"}
    assert json.loads(pub.messages[1][1])["value"] is None


def test_publisher_only_journal_is_enabled(tmp_path: Path) -> None:
    pub = FakePublisher()
    journal = Journal(None, farmer="f", publisher=pub, logger=LOG)
    assert journal.enabled
    journal.record("start", T0)
    assert len(pub.messages) == 1
    assert list(tmp_path.iterdir()) == []


def test_publish_failure_still_writes_file_and_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("journal_publish_test")
    pub = FakePublisher(fail=True)
    journal = Journal(str(tmp_path), farmer="f", publisher=pub, logger=logger)
    with caplog.at_level(logging.INFO, logger="journal_publish_test"):
        journal.record("a", T0)
        journal.record("b", T0)
        pub.fail = False
        journal.record("c", T0)

    assert [e["type"] for e in read(tmp_path / "2026-11-23.jsonl")] == ["a", "b", "c"]
    assert len(pub.messages) == 1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert any("again" in r.getMessage() for r in caplog.records)


def test_journal_signals_records_returned_signals(tmp_path: Path) -> None:
    from core.journal import journal_signals
    from core.types import Signal

    class Strat:
        def __init__(self) -> None:
            self.n = 0

        def check(self, tick: Tick, **kwargs: Any) -> Signal | None:
            self.n += 1
            if self.n == 2:
                return Signal(
                    timestamp=tick.t,
                    direction="LONG",
                    entry=tick.price,
                    size=2,
                    profit_target=21010.0,
                    stop_target=20990.0,
                )
            return None

    pub = FakePublisher()
    journal = Journal(str(tmp_path), farmer="f", publisher=pub, logger=LOG)
    strat = Strat()
    journal_signals(strat, journal)

    results = [strat.check(tick(m, 21000.0), in_position=False) for m in range(3)]
    assert results[0] is None and results[2] is None
    assert results[1] is not None and results[1].size == 2

    events = read(tmp_path / "2026-11-23.jsonl")
    assert len(events) == 1
    e = events[0]
    assert e["type"] == "signal" and e["kind"] == "Signal"
    assert e["direction"] == "LONG" and e["size"] == 2
    assert e["entry"] == 21000.0 and e["stop_target"] == 20990.0
    assert e["symbol"] == "MNQZ6"
    assert "timestamp" not in e
    assert len(pub.messages) == 1


def test_resumed_position_is_a_resume_event_not_a_fill(tmp_path: Path) -> None:
    journal = Journal(str(tmp_path), farmer="mes_daily_ibs")
    opened = datetime(2026, 11, 20, tzinfo=timezone.utc)

    def resume(tk: Tick, state: TickerState) -> None:
        state.position = Position(
            timestamp=opened,
            direction="SHORT",
            entries=[Entry(price=21000.0, size=1)],
            tick_size=TICK_SIZE,
            tick_value=TICK_VALUE,
            stop_loss=21100.0,
            resumed=True,
        )

    def close(tk: Tick, state: TickerState) -> None:
        assert state.position is not None
        state.total_pnl += state.position.close(tk.price)
        state.position = None

    handler = JournalingHandler(
        scripted({0: resume, 2: close}), journal, now=lambda: T0
    )
    state = TickerState(strategy=None)  # type: ignore[arg-type]
    for i, price in enumerate([21040.0, 21030.0, 20990.0]):
        handler(tick(i, price), LOG, state)

    events = read(tmp_path / "2026-11-23.jsonl")
    assert [e["type"] for e in events] == ["resume", "fill", "trade"]
    r = events[0]
    assert r["avg_price"] == 21000.0 and r["price"] == 21040.0
    assert r["opened"] == "2026-11-20T00:00:00Z" and r["stop_loss"] == 21100.0
    assert events[1]["action"] == "close"
    # The trade's PnL counts from the original entry: 10 points short = 40 ticks x $0.50
    trade = events[2]
    assert trade["trade_id"] == r["trade_id"]
    assert trade["pnl"] == 20.0 and trade["avg_entry"] == 21000.0
    assert trade["opened"] == "2026-11-20T00:00:00Z"
