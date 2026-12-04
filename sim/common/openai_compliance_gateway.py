"""Ship OpenAI Compliance records into ``ai.raw.openai.compliance_logs``.

That dataset is filled only through logs-gateway's **internal** REST route
(``/internal/logs/v1/{bulk,singles}``) with:

- ``cx-source-integration-type: openai``
- ``cx-entity-type: rawOpenAiComplianceLogs``

Public ingress and OTLP do **not** accept those headers (see
``coralogix/logs-gateway`` ``docs/cxai-integrations.md``). Demo/sim traffic must
either reach logs-gateway in-cluster (or via port-forward) or wait for a
supported public/OTLP route.

``text`` is the JSON envelope ``{stream, data, resource}`` the drawer queries as
``$d.stream`` / ``$d.data``.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

log = logging.getLogger("sim.openai_compliance_gateway")

SOURCE_INTEGRATION_TYPE = "openai"
ENTITY_TYPE = "rawOpenAiComplianceLogs"


class GatewayComplianceLogger:
    """Buffers LogRecord-shaped emits and POSTs them to logs-gateway ``/internal``."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        application_name: str = "",
        subsystem_name: str = "",
        batch_size: int = 256,
        timeout_sec: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.application_name = application_name
        self.subsystem_name = subsystem_name
        self.batch_size = max(1, batch_size)
        self.timeout_sec = timeout_sec
        self._pending: list[dict[str, Any]] = []
        # Tests / runtime look for ``.resource`` on the OTLP logger; keep a stub.
        self.resource = None

    def emit(self, record: Any) -> None:
        body = record.body
        if not isinstance(body, str):
            body = json.dumps(body, separators=(",", ":"))
        ts = getattr(record, "timestamp", None) or getattr(record, "time_unix_nano", None)
        if ts is None:
            import time as _time

            ts = _time.time_ns()
        self._pending.append(
            {
                "severity": 3,  # Info
                "text": body,
                "hiResTimestamp": str(int(ts)),
            }
        )
        if len(self._pending) >= self.batch_size:
            self.force_flush()

    def force_flush(self) -> bool:
        if not self._pending:
            return True
        entries, self._pending = self._pending, []
        ok = True
        for i in range(0, len(entries), self.batch_size):
            chunk = entries[i : i + self.batch_size]
            if not self._post_bulk(chunk):
                ok = False
        return ok

    def _post_bulk(self, entries: list[dict[str, Any]]) -> bool:
        url = f"{self.base_url}/internal/logs/v1/bulk"
        payload = {
            "applicationName": self.application_name,
            "subsystemName": self.subsystem_name,
            "logEntries": entries,
        }
        data = json.dumps(payload, separators=(",", ":")).encode()
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "cx-source-integration-type": SOURCE_INTEGRATION_TYPE,
                "cx-entity-type": ENTITY_TYPE,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                if resp.status >= 300:
                    log.error(
                        "compliance gateway POST %s -> HTTP %s", url, resp.status
                    )
                    return False
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            log.error(
                "compliance gateway POST %s -> HTTP %s: %s", url, exc.code, body
            )
            return False
        except Exception:
            log.exception("compliance gateway POST %s failed", url)
            return False
        log.debug("compliance gateway posted %d entries to %s", len(entries), url)
        return True


def gateway_url_from_env() -> str:
    return (
        os.environ.get("SIM_OPENAI_COMPLIANCE_LOGS_GATEWAY_URL", "").strip()
        or os.environ.get("CORALOGIX_LOGS_GATEWAY_URL", "").strip()
    )


def api_key_from_env() -> str:
    return (
        os.environ.get("CORALOGIX_PRIVATE_KEY", "").strip()
        or os.environ.get("CORALOGIX_API_KEY", "").strip()
    )
