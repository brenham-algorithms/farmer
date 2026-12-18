import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, List, Sequence

import pytest
from almanac import TradeReader, TradeRow
from almanac.verify import farmer_ticks

import aggregators.questdb
from aggregators import CsvAggregator, QuestDbAggregator, build_aggregator
from api.models import (
    AggregationParams,
    CsvDataSource,
    ExhaustionFadeParams,
    QuestDbDataSource,
    RedisDataSource,
    StrategyConfig,
    TickerParams,
)
from backtest.data import TradeData
from config import init_null_logger
from core import Tick, Ticker
from strategies import Dummy
from tickers import CsvTicker, QuestDbTicker, TickerState

from .test_csv_ticker import ROLL_DAY, SYMBOLS, make_params, make_source, write_day


class FakeReader(TradeReader):
    """Serves fixed rows for any day, recording what was asked for."""

    def __init__(self, rows: List[TradeRow]) -> None:
        self.rows = rows
        self.calls: List[tuple[List[str], str, str]] = []
        self.closed = False

    def iter_day(
        self, symbols: Sequence[str], trade_date: str | date, source: str = ""
    ) -> Iterator[TradeRow]:
        self.calls.append((list(symbols), str(trade_date), source))
        return iter(self.rows)

    def close(self) -> None:
        self.closed = True


def csv_rows(path: Path, symbols: List[str]) -> List[TradeRow]:
    # What almanac returns for this file: its trades for the listed symbols, in file order
    return [TradeRow(*t) for t in farmer_ticks(path, symbols)]


def questdb_params(csv_params: TickerParams) -> TickerParams:
    csv = csv_params.data_source
    assert isinstance(csv, CsvDataSource)
    return TickerParams(
        data_source=QuestDbDataSource(
            source="databento", symbols=csv.symbols, roll=csv.roll
        )
    )


def collect(
    ticks: List[Tick],
) -> Callable[[Tick, logging.Logger, TickerState], None]:
    def handler(tick: Tick, logger: logging.Logger, state: TickerState) -> None:
        ticks.append(tick)

    return handler


def test_questdb_ticker_matches_csv_ticker(tmp_path: Path) -> None:
    write_day(tmp_path, ROLL_DAY)
    params = make_params(tmp_path)
    reader = FakeReader(csv_rows(tmp_path / "glbx-mdp3-20261214.trades.csv", SYMBOLS))
    logger = init_null_logger("INFO")

    from_csv: List[Tick] = []
    csv_ticker = CsvTicker(
        logger,
        params.model_copy(),
        collect(from_csv),
        TickerState(strategy=Dummy()),
        "20261214",
    )
    csv_ticker.start()

    from_questdb: List[Tick] = []
    questdb_ticker = QuestDbTicker(
        logger,
        questdb_params(params),
        collect(from_questdb),
        TickerState(strategy=Dummy()),
        "20261214",
        reader,
    )
    ticker: Ticker = questdb_ticker
    ticker.start()

    assert len(from_questdb) == 4
    assert from_questdb == from_csv
    assert questdb_ticker.last_tick == csv_ticker.last_tick
    assert questdb_ticker.current_symbol == csv_ticker.current_symbol == "MESH7"
    assert questdb_ticker.symbol_volumes == csv_ticker.symbol_volumes
    assert reader.calls == [(["MESZ6", "MESH7"], "20261214", "databento")]


def test_questdb_aggregator_builds_the_same_candles_as_csv(tmp_path: Path) -> None:
    write_day(tmp_path, ROLL_DAY)
    params = make_params(tmp_path)
    reader = FakeReader(csv_rows(tmp_path / "glbx-mdp3-20261214.trades.csv", SYMBOLS))
    agg = AggregationParams(
        data_source=params.data_source, lookback_days=1, candle_length=5
    )
    logger = init_null_logger("INFO")
    day = date(2026, 12, 14)

    qdb_agg = agg.model_copy(update={"data_source": questdb_params(params).data_source})
    from_csv = CsvAggregator(logger, agg, day, day)
    from_questdb = QuestDbAggregator(logger, qdb_agg, day, day, reader)

    assert from_questdb.get_candles() == from_csv.get_candles()
    assert from_csv.candles != []


def test_questdb_aggregator_tries_every_day_in_the_range(tmp_path: Path) -> None:
    params = make_params(tmp_path)
    reader = FakeReader(
        [
            TradeRow(
                t=datetime(2026, 12, 14, 15, tzinfo=timezone.utc),
                price=7000.0,
                size=1,
                side="B",
                symbol="MESZ6",
            )
        ]
    )
    params = questdb_params(params)
    agg = AggregationParams(
        data_source=params.data_source, lookback_days=3, candle_length=5
    )
    aggregator = QuestDbAggregator(
        init_null_logger("INFO"),
        agg,
        date(2026, 12, 12),
        date(2026, 12, 14),
        reader,
    )
    aggregator.get_candles()

    assert [c[1] for c in reader.calls] == ["20261212", "20261213", "20261214"]


def test_aggregator_with_no_days_says_so(tmp_path: Path) -> None:
    params = make_params(tmp_path)
    agg = AggregationParams(
        data_source=params.data_source, lookback_days=1, candle_length=5
    )
    # The CSV data dir has no files in the range
    aggregator = CsvAggregator(
        init_null_logger("INFO"), agg, date(2026, 12, 12), date(2026, 12, 14)
    )

    with pytest.raises(RuntimeError, match="no days with data"):
        aggregator.get_candles()


def test_aggregator_rejects_a_live_data_source() -> None:
    agg = AggregationParams(
        data_source=RedisDataSource(contract_id="CON.F.US.MES.H27"),
        lookback_days=1,
        candle_length=5,
    )
    with pytest.raises(ValueError, match="replays trades, not data_source redis"):
        CsvAggregator(
            init_null_logger("INFO"), agg, date(2026, 12, 14), date(2026, 12, 14)
        )


def test_trade_data_shares_its_roll_with_seeding_from_the_same_source(
    tmp_path: Path,
) -> None:
    write_day(tmp_path, ROLL_DAY)
    params = make_params(tmp_path)
    logger = init_null_logger("INFO")
    day = date(2026, 12, 14)
    same = AggregationParams(
        data_source=params.data_source, lookback_days=1, candle_length=5
    )
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    write_day(other_dir, ROLL_DAY)
    other = AggregationParams(
        data_source=make_source(other_dir), lookback_days=1, candle_length=5
    )

    with TradeData(logger, params) as data:
        seeded = data.aggregator(same, day, day)
        separate = data.aggregator(other, day, day)
        assert isinstance(seeded, CsvAggregator)
        assert isinstance(separate, CsvAggregator)
        assert seeded.roll is data.roll
        assert separate.roll is not data.roll

        # Seeding through the roll day leaves the run on the new contract
        seeded.get_candles()
        assert data.roll.current_symbol == "MESH7"
        ticker = data.ticker(collect([]), TickerState(strategy=Dummy()), "20261214")
        assert ticker.roll is data.roll


def test_build_aggregator_reads_questdb_and_closes_its_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    params = questdb_params(make_params(tmp_path))
    reader = FakeReader(
        [
            TradeRow(
                t=datetime(2026, 12, 14, 15, tzinfo=timezone.utc),
                price=7000.0,
                size=1,
                side="B",
                symbol="MESZ6",
            )
        ]
    )
    monkeypatch.setattr(aggregators.questdb, "open_trade_reader", lambda _: reader)
    # Replaying trades needs nothing from ticker_params
    conf = StrategyConfig(
        aggregation_params=AggregationParams(
            data_source=params.data_source, lookback_days=2, candle_length=5
        ),
        strategy_params=ExhaustionFadeParams(tick_size=0.25, tick_value=0.50),
    )

    aggregator = build_aggregator(conf, init_null_logger("INFO"))
    assert isinstance(aggregator, QuestDbAggregator)
    candles = aggregator.get_candles()

    assert [c["o"] for c in candles] == [7000.0]
    assert len(reader.calls) == 3
    assert reader.closed
    assert aggregator.reader is None
