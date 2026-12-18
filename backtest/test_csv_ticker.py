import logging
from pathlib import Path
from typing import List

from api.models import ContractRollParams, CsvDataSource, TickerParams
from config import init_null_logger
from core import Tick, Ticker
from strategies import Dummy
from tickers import ContractRoll, CsvTicker, TickerState

HEADER = "ts_recv,ts_event,rtype,publisher_id,instrument_id,action,side,depth,price,size,flags,ts_in_delta,sequence,symbol"


def row(ts: str, action: str, side: str, price: float, size: int, symbol: str) -> str:
    return f"{ts},{ts},0,1,1,{action},{side},0,{price},{size},0,0,0,{symbol}"


def write_day(data_dir: Path, rows: List[str], day: str = "20261214") -> None:
    path = data_dir / f"glbx-mdp3-{day}.trades.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n")


SYMBOLS = ["MESZ6", "MESH7"]


def make_source(data_dir: Path) -> CsvDataSource:
    return CsvDataSource(
        data_dir=str(data_dir),
        symbols=SYMBOLS,
        roll=ContractRollParams(
            start_symbol="MESZ6", pct_margin=0.0, abs_margin=5, min_total_volume=10
        ),
    )


def make_params(data_dir: Path) -> TickerParams:
    return TickerParams(data_source=make_source(data_dir))


# A day where MESH7 takes over from MESZ6, with a non-trade and another product mixed in
ROLL_DAY = [
    row("2026-12-14T14:30:00.123456789Z", "T", "B", 7000.25, 4, "MESZ6"),
    row("2026-12-14T14:30:01.000000000Z", "A", "B", 7000.00, 9, "MESZ6"),
    row("2026-12-14T14:30:02.000000000Z", "T", "A", 7001.00, 2, "MESH7"),
    row("2026-12-14T14:30:03.000000000Z", "T", "A", 1.00, 2, "ESZ6"),
    row("2026-12-14T14:30:04.000000000Z", "T", "A", 7000.50, 3, "MESZ6"),
    row("2026-12-14T14:30:05.000000000Z", "T", "B", 7002.00, 20, "MESH7"),
    row("2026-12-14T14:30:06.000000000Z", "T", "A", 7000.75, 1, "MESZ6"),
    row("2026-12-14T14:30:07.000000000Z", "T", "B", 7002.25, 5, "MESH7"),
]


def test_start_feeds_active_contract_ticks_to_the_handler(tmp_path: Path) -> None:
    write_day(tmp_path, ROLL_DAY)

    seen: List[Tick] = []

    def handler(tick: Tick, logger: logging.Logger, state: TickerState) -> None:
        state.tick_counter += 1
        seen.append(tick)

    state = TickerState(strategy=Dummy())
    csv_ticker = CsvTicker(
        init_null_logger("INFO"), make_params(tmp_path), handler, state, "20261214"
    )
    ticker: Ticker = csv_ticker
    ticker.start()

    # Only trades of the active contract; MESH7 takes over once its volume leads
    assert [(t.symbol, t.price, t.size, t.side) for t in seen] == [
        ("MESZ6", 7000.25, 4, "B"),
        ("MESZ6", 7000.50, 3, "A"),
        ("MESH7", 7002.00, 20, "B"),
        ("MESH7", 7002.25, 5, "B"),
    ]
    assert seen[0].t.isoformat() == "2026-12-14T14:30:00.123456+00:00"
    assert state.tick_counter == 4
    assert csv_ticker.last_tick == seen[-1]
    assert csv_ticker.current_symbol == "MESH7"


def test_last_tick_is_none_when_no_trades_match(tmp_path: Path) -> None:
    write_day(tmp_path, [row("2026-12-14T14:30:00.0Z", "T", "B", 1.00, 1, "ESZ6")])

    calls: List[Tick] = []
    csv_ticker = CsvTicker(
        init_null_logger("INFO"),
        make_params(tmp_path),
        lambda tick, logger, state: calls.append(tick),
        TickerState(strategy=Dummy()),
        "20261214",
    )
    csv_ticker.start()

    assert calls == []
    assert csv_ticker.last_tick is None


def test_a_shared_roll_carries_the_contract_to_the_next_day(tmp_path: Path) -> None:
    write_day(tmp_path, ROLL_DAY)
    # Too little volume on the next day to switch contracts either way
    next_day = [
        row("2026-12-15T14:30:00.0Z", "T", "B", 7000.00, 1, "MESZ6"),
        row("2026-12-15T14:30:01.0Z", "T", "B", 7003.00, 1, "MESH7"),
    ]
    write_day(tmp_path, next_day, "20261215")
    logger = init_null_logger("INFO")
    params = make_params(tmp_path)

    def run_day(day: str, roll: ContractRoll | None) -> List[str]:
        seen: List[Tick] = []
        CsvTicker(
            logger,
            params,
            lambda tick, logger, state: seen.append(tick),
            TickerState(strategy=Dummy()),
            day,
            roll,
        ).start()
        return [t.symbol for t in seen]

    roll = ContractRoll(logger, make_source(tmp_path))
    run_day("20261214", roll)
    assert roll.current_symbol == "MESH7"
    assert run_day("20261215", roll) == ["MESH7"]
    assert roll.symbol_volumes == {"MESZ6": 1, "MESH7": 1}

    # Without the run's roll, each day starts over on roll.start_symbol
    assert run_day("20261215", None) == ["MESZ6"]
