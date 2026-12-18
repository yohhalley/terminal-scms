"""Entrypoint for python -m historian."""
from __future__ import annotations

import logging

from historian.config import HistorianConfig
from historian.subscriber import HistorianSubscriber


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = HistorianConfig.from_env()
    HistorianSubscriber(config).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
