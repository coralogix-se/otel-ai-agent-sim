"""Standalone process: Codex Compliance + Analytics gauges.

Run with ``python -m sim.codex_compliance``. Separate from ``sim.codex`` (CLI spans).
"""

from __future__ import annotations

import logging
import os
import sys
import time

from prometheus_client import CollectorRegistry, start_http_server

import prometheus_rw
from sim.common.env import _env_bool, _env_int
from sim.codex_compliance.constants import cx_app, cx_sub, log_sub
from sim.codex_compliance.rest_logs import TARGETS_ENV, RestLogSender, targets_from_env
from sim.codex_compliance.runtime import CodexComplianceSim

log = logging.getLogger("sim.codex_compliance")


def _configure_logging() -> None:
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


def _build_log_senders() -> list[RestLogSender]:
    """REST senders for the raw Compliance log the Codex session drawer reads.

    Metrics only with ``SIM_CODEX_COMPLIANCE_LOGS_ENABLED=false`` or with no target.
    """
    if not _env_bool("SIM_CODEX_COMPLIANCE_LOGS_ENABLED", True):
        return []
    senders = [RestLogSender(target) for target in targets_from_env()]
    if not senders:
        log.warning("Codex Compliance raw log is off: no target in %s", TARGETS_ENV)
    for sender in senders:
        log.info(
            "Codex Compliance raw log -> %s (%s) as app=%s subsystem=%s",
            sender.name,
            sender.url,
            cx_app(),
            log_sub(),
        )
    return senders


def main() -> None:
    _configure_logging()
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry, log_senders=_build_log_senders())

    metrics_port = _env_int("PROMETHEUS_METRICS_PORT", 9092)
    start_http_server(metrics_port, registry=registry)

    rw_url = prometheus_rw.resolve_prometheus_remote_write_url()
    rw_key = os.environ.get("CORALOGIX_PRIVATE_KEY", "").strip()
    do_rw = bool(rw_key) and _env_bool("PROMETHEUS_REMOTE_WRITE_ENABLED", False)
    rw_stop = None
    if do_rw:
        os.environ.setdefault("PROMETHEUS_RW_JOB", "otel-codex-compliance-sim")
        os.environ.setdefault("PROMETHEUS_RW_INSTANCE", f"localhost:{metrics_port}")
        try:
            prometheus_rw.push_remote_write(registry, rw_url, rw_key)
        except Exception:
            log.exception("prometheus remote_write: initial push failed")
        export_sec = max(5, _env_int("PROMETHEUS_RW_INTERVAL_SEC", 15))
        rw_stop, _ = prometheus_rw.start_push_thread(registry, export_sec, rw_url, rw_key)

    interval = max(15, _env_int("SIM_CODEX_COMPLIANCE_INTERVAL_SEC", 60))
    iterations = _env_int("TRACE_ITERATIONS", 0)
    log.info(
        "Codex Compliance simulator started (Prometheus :%d; remote_write=%s; interval=%ss; "
        "app=%s subsystem=%s; workspaces=%d; seats=%d)",
        metrics_port,
        "on" if do_rw else "off",
        interval,
        cx_app(),
        cx_sub(),
        len(sim.workspaces),
        len(sim.seats),
    )
    n = 0
    try:
        while True:
            sim.emit_cycle()
            n += 1
            if iterations and n >= iterations:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        log.info("shutting down")
    finally:
        if rw_stop is not None:
            rw_stop.set()
            prometheus_rw.push_once_safe(registry, rw_url, rw_key)


if __name__ == "__main__":
    main()
