"""Standalone process: Codex Compliance + Analytics gauges.

Run with ``python -m sim.codex_compliance``. Separate from ``sim.codex`` (CLI spans).

Raw Compliance logs for the Codex session drawer must go through logs-gateway's
internal REST route into ``ai.raw.openai.compliance_logs`` — OTLP lands in
``default/logs`` and the drawer stays empty (AICE-1396).
"""

from __future__ import annotations

import logging
import os
import sys
import time

from prometheus_client import CollectorRegistry, start_http_server

import prometheus_rw
from sim.common.env import _env_bool, _env_int
from sim.common.openai_compliance_gateway import (
    GatewayComplianceLogger,
    api_key_from_env,
    gateway_url_from_env,
)
from sim.codex_compliance.constants import cx_app, cx_sub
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


def _build_compliance_logger() -> GatewayComplianceLogger | None:
    """Internal logs-gateway client for ``ai.raw.openai.compliance_logs``.

    Off with ``SIM_CODEX_COMPLIANCE_LOGS_ENABLED=false``. Requires
    ``SIM_OPENAI_COMPLIANCE_LOGS_GATEWAY_URL`` (or ``CORALOGIX_LOGS_GATEWAY_URL``)
    and a Send-Your-Data key — OTLP is intentionally not used.
    """
    if not _env_bool("SIM_CODEX_COMPLIANCE_LOGS_ENABLED", True):
        log.info("Codex Compliance raw logs disabled (SIM_CODEX_COMPLIANCE_LOGS_ENABLED=false)")
        return None
    gateway = gateway_url_from_env()
    if not gateway:
        log.warning(
            "Codex Compliance raw logs disabled: set SIM_OPENAI_COMPLIANCE_LOGS_GATEWAY_URL "
            "to logs-gateway (e.g. http://logs-gateway:8080 or a port-forward). "
            "OTLP cannot route into ai.raw.openai.compliance_logs."
        )
        return None
    key = api_key_from_env()
    if not key:
        log.warning(
            "Codex Compliance raw logs disabled: set CORALOGIX_PRIVATE_KEY (or CORALOGIX_API_KEY) "
            "for logs-gateway auth"
        )
        return None
    logger = GatewayComplianceLogger(
        base_url=gateway,
        api_key=key,
        application_name=cx_app(),
        subsystem_name=cx_sub(),
        batch_size=_env_int("SIM_CODEX_COMPLIANCE_LOG_BATCH", 256),
    )
    log.info(
        "Codex Compliance raw log -> %s/internal/logs/v1/bulk "
        "(cx-source-integration-type=openai, cx-entity-type=rawOpenAiComplianceLogs)",
        gateway.rstrip("/"),
    )
    return logger


def main() -> None:
    _configure_logging()
    compliance_logger = _build_compliance_logger()
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry, logger=compliance_logger)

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
        "app=%s subsystem=%s; workspaces=%d; seats=%d; raw_logs=%s)",
        metrics_port,
        "on" if do_rw else "off",
        interval,
        cx_app(),
        cx_sub(),
        len(sim.workspaces),
        len(sim.seats),
        "gateway" if compliance_logger else "off",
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
        if compliance_logger is not None:
            compliance_logger.force_flush()
        if rw_stop is not None:
            rw_stop.set()
            prometheus_rw.push_once_safe(registry, rw_url, rw_key)


if __name__ == "__main__":
    main()
