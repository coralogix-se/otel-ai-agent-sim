"""Standalone process: ChatGPT Enterprise adoption + compliance posture gauges.

Run with ``python -m sim.chatgpt_enterprise``. Separate from ``sim.openai`` (API Platform)
and the generic ChatGPT agent loop in ``app.py``.

OTLP logs (``openai.compliance.costs``) go to ``otel-collector-codeagentsim`` so Member
drawer Consumption can read them once they land in ``ai.raw.openai.compliance_logs``.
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
from sim.chatgpt_enterprise.constants import cx_app, cx_sub
from sim.chatgpt_enterprise.runtime import ChatGPTEnterpriseSim
from sim.common.env import _env_bool, _env_int

log = logging.getLogger("sim.chatgpt_enterprise")


def _configure_logging() -> None:
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


def _resolve_otlp_config() -> tuple[str, bool, tuple[tuple[str, str], ...] | None]:
    raw = os.environ.get("OTLP_ENDPOINT", "").strip()
    region = os.environ.get("CORALOGIX_REGION", "").strip().lower()
    key = os.environ.get("CORALOGIX_PRIVATE_KEY", "").strip()
    if raw:
        endpoint = raw
    elif region:
        endpoint = f"ingress.{region}.coralogix.com:443"
    else:
        endpoint = "otel-collector-codeagentsim:24317"
    hostport = endpoint.split("://", 1)[-1]
    default_insecure = not (hostport.endswith(":443") or ":443" in hostport)
    insecure = _env_bool("OTLP_INSECURE", default_insecure)
    headers: tuple[tuple[str, str], ...] | None = None
    if key:
        headers = (("authorization", f"Bearer {key}"),)
    return endpoint, insecure, headers


def main() -> None:
    _configure_logging()
    endpoint, insecure, otlp_headers = _resolve_otlp_config()
    otlp_kw: dict = {"endpoint": endpoint, "insecure": insecure}
    if otlp_headers:
        otlp_kw["headers"] = otlp_headers

    # service.name → Coralogix serviceName; match kb openai_integration rows.
    service_name = (
        os.environ.get("OTEL_SERVICE_NAME", "").strip() or "openai-integration"
    )
    resource = Resource.create(
        {
            "service.name": service_name,
            "cx.application.name": cx_app(),
            "cx.subsystem.name": cx_sub(),
            "cx.dataset": "ai.compliance.openai",
            "cx.integration.source.type": "openai_integration",
            "cx.integration.source.version": "1.0.0",
            "deployment.environment": os.environ.get("DEPLOYMENT_ENVIRONMENT", "codeagentsim"),
        }
    )
    log_exporter = OTLPLogExporter(**otlp_kw)
    log_provider = LoggerProvider(resource=resource)
    log_provider.add_log_record_processor(
        BatchLogRecordProcessor(
            log_exporter,
            max_queue_size=2048,
            schedule_delay_millis=1000.0,
            max_export_batch_size=256,
        )
    )
    otlp_logger = log_provider.get_logger("openai.compliance", "1.0.0")

    registry = CollectorRegistry()
    sim = ChatGPTEnterpriseSim(registry=registry, logger=otlp_logger)

    metrics_port = _env_int("PROMETHEUS_METRICS_PORT", 9093)
    start_http_server(metrics_port, registry=registry)

    rw_url = prometheus_rw.resolve_prometheus_remote_write_url()
    rw_key = os.environ.get("CORALOGIX_PRIVATE_KEY", "").strip()
    do_rw = bool(rw_key) and _env_bool("PROMETHEUS_REMOTE_WRITE_ENABLED", False)
    rw_stop = None
    if do_rw:
        os.environ.setdefault("PROMETHEUS_RW_JOB", "otel-chatgpt-enterprise-sim")
        os.environ.setdefault("PROMETHEUS_RW_INSTANCE", f"localhost:{metrics_port}")
        try:
            prometheus_rw.push_remote_write(registry, rw_url, rw_key)
        except Exception:
            log.exception("prometheus remote_write: initial push failed")
        export_sec = max(5, _env_int("PROMETHEUS_RW_INTERVAL_SEC", 15))
        rw_stop, _ = prometheus_rw.start_push_thread(registry, export_sec, rw_url, rw_key)

    interval = max(15, _env_int("SIM_CHATGPT_ENTERPRISE_INTERVAL_SEC", 60))
    iterations = _env_int("TRACE_ITERATIONS", 0)
    log.info(
        "ChatGPT Enterprise simulator started (OTLP logs -> %s; Prometheus :%d; "
        "remote_write=%s; interval=%ss; app=%s subsystem=%s; workspaces=%d; seats=%d)",
        endpoint,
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
        log_provider.force_flush()
        log_provider.shutdown()
        if rw_stop is not None:
            rw_stop.set()
            prometheus_rw.push_once_safe(registry, rw_url, rw_key)


if __name__ == "__main__":
    main()
