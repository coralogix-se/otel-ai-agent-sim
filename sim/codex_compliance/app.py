"""Standalone process: Codex Compliance + Analytics gauges.

Run with ``python -m sim.codex_compliance``. Separate from ``sim.codex`` (CLI spans).
"""

from __future__ import annotations

import logging
import os
import sys
import time

from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from prometheus_client import CollectorRegistry, start_http_server

import prometheus_rw
from sim.common.env import _env_bool, _env_int
from sim.common.otel import _resolve_otlp_config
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


def _build_log_provider() -> LoggerProvider | None:
    """OTLP logs for the raw Compliance log the Codex session drawer reads.

    Off with ``SIM_CODEX_COMPLIANCE_LOGS_ENABLED=false`` (metrics only).
    """
    if not _env_bool("SIM_CODEX_COMPLIANCE_LOGS_ENABLED", True):
        return None
    endpoint, insecure, headers = _resolve_otlp_config()
    otlp_kw: dict = {"endpoint": endpoint, "insecure": insecure}
    if headers:
        otlp_kw["headers"] = headers
    resource = Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", "").strip()
            or "openai-integration",
            "cx.application.name": cx_app(),
            "cx.subsystem.name": cx_sub(),
            "cx.dataset": "ai.compliance.openai",
            "cx.integration.source.type": "openai_integration",
            "cx.integration.source.version": "1.0.0",
            "deployment.environment": os.environ.get("DEPLOYMENT_ENVIRONMENT", "codeagentsim"),
        }
    )
    provider = LoggerProvider(resource=resource)
    # Startup sends every backfilled session at once (~tens of thousands of records):
    # the queue must hold them or the processor drops the overflow.
    provider.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(**otlp_kw),
            max_queue_size=_env_int("SIM_CODEX_COMPLIANCE_LOG_QUEUE", 200_000),
            schedule_delay_millis=1000.0,
            max_export_batch_size=512,
        )
    )
    log.info("Codex Compliance raw log -> %s", endpoint)
    return provider


def main() -> None:
    _configure_logging()
    log_provider = _build_log_provider()
    otlp_logger = (
        log_provider.get_logger("openai.compliance", "1.0.0") if log_provider else None
    )
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry, logger=otlp_logger)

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
        if log_provider is not None:
            log_provider.force_flush()
            log_provider.shutdown()
        if rw_stop is not None:
            rw_stop.set()
            prometheus_rw.push_once_safe(registry, rw_url, rw_key)


if __name__ == "__main__":
    main()
