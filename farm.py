import argparse
import os
from typing import Optional, Tuple

import redis

from config import FarmSettings, init_backtest_logger
from core.journal import Journal
from farm import Farmer


def parse_host_port(value: str, default_port: int = 6379) -> Tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep:
        return value, default_port
    return host, int(port)


def main(args, overrides=None) -> None:
    log_dir = os.path.join(args.log_dir, args.name) if args.log_dir else None
    logger = init_backtest_logger(args.level, log_dir=log_dir)

    settings = FarmSettings.build(args, overrides=overrides)

    # Look up the specified farmer in settings and raise an error if not present
    strategy_conf = None
    for farmer in settings.farmers:
        if farmer.name == args.name:
            strategy_conf = farmer.strategy
            break
    if strategy_conf is None:
        raise ValueError(f"Farmer '{args.name}' not found in configuration")

    journal: Optional[Journal] = None
    publisher = None
    if args.events_redis:
        host, port = parse_host_port(args.events_redis)
        publisher = redis.Redis(host=host, port=port, socket_timeout=2).publish
    if args.journal_dir or publisher:
        journal_dir = (
            os.path.join(args.journal_dir, args.name) if args.journal_dir else None
        )
        journal = Journal(
            journal_dir, farmer=args.name, publisher=publisher, logger=logger
        )

    farmer = Farmer(logger, strategy_conf, journal=journal)

    farmer.start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Modular quant trading bot",
    )
    FarmSettings.set_args(parser)
    args, unknown = parser.parse_known_args()

    main(args, unknown)
