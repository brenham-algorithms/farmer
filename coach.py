"""
The coach service: noise-area context and farmer-signal setups, as alerts on Redis
channel coach:alerts (run coach_client.py where you trade to see and hear them).

  python coach.py --config config.yaml --alerts-dir data/coach --log-dir data/logs

Settings: the coach: section of the config. The noise-area band, the ticks and the
seeding come from the farmer named in coach.noise.farmer.
"""

import argparse
import os

import redis
import yaml

from api.models import CoachSettings, FarmerConfig, RedisDataSource
from coach.service import build_coach, run
from config import init_backtest_logger


def main() -> None:
    parser = argparse.ArgumentParser(description="Trading coach")
    parser.add_argument("--config", default="config.yaml", help="Config file path")
    parser.add_argument("--level", default="INFO", help="Logging level")
    parser.add_argument(
        "--log-dir", default=None, help="Also log per session to {log-dir}/coach/"
    )
    parser.add_argument(
        "--alerts-dir", default=None, help="Write alerts to {alerts-dir}/{date}.jsonl"
    )
    args = parser.parse_args()

    log_dir = os.path.join(args.log_dir, "coach") if args.log_dir else None
    logger = init_backtest_logger(args.level, log_dir=log_dir)

    with open(args.config) as f:
        raw = yaml.safe_load(f) or {}
    settings = CoachSettings(**(raw.get("coach") or {}))
    farmers = [FarmerConfig(**f) for f in raw.get("farmers", [])]

    noise_farmer = next(f for f in farmers if f.name == settings.noise.farmer)
    assert noise_farmer.strategy.ticker_params is not None
    data_source = noise_farmer.strategy.ticker_params.data_source
    assert isinstance(data_source, RedisDataSource)
    client = redis.Redis(host=data_source.redis_host, port=data_source.redis_port)

    coach = build_coach(
        settings, farmers, logger, publisher=client.publish, alerts_dir=args.alerts_dir
    )
    run(coach, data_source, client, logger)


if __name__ == "__main__":
    main()
