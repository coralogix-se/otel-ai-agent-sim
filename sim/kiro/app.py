"""Standalone process: Kiro daily metrics and the AWS bill for the AI Center Kiro dashboard.

Run with ``python -m sim.kiro``. The collector scrapes ``:PROMETHEUS_METRICS_PORT``.
"""

from __future__ import annotations

import logging
import os
import sys
import time

from prometheus_client import CollectorRegistry, start_http_server

from sim.common.env import _env_int
from sim.kiro.constants import daily_minute_utc, profile_id, window_sec
from sim.kiro.runtime import KiroCollector, users

log = logging.getLogger("sim.kiro")


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    registry = CollectorRegistry()
    registry.register(KiroCollector())

    metrics_port = _env_int("PROMETHEUS_METRICS_PORT", 9094)
    start_http_server(metrics_port, registry=registry)
    log.info(
        "Kiro simulator started (Prometheus :%d; users=%d; profile=%s; "
        "daily batch at minute %d UTC, bill every 6h, window %ds)",
        metrics_port,
        len(users()),
        profile_id(),
        daily_minute_utc(),
        window_sec(),
    )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log.info("shutting down")


if __name__ == "__main__":
    main()
