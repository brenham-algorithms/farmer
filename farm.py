import argparse
import os

from config import FarmSettings, init_backtest_logger
from core.journal import Journal
from farm import Farmer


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

    journal = None
    if args.journal_dir:
        journal = Journal(os.path.join(args.journal_dir, args.name), farmer=args.name)

    farmer = Farmer(logger, strategy_conf, journal=journal)

    farmer.start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Modular quant trading bot",
    )
    FarmSettings.set_args(parser)
    args, unknown = parser.parse_known_args()

    main(args, unknown)
