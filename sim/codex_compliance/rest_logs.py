"""REST logs API transport for the raw Compliance log (Codex session drawer).

OTLP cannot feed the drawer: logs-gateway stores an OTLP record as ``$d.logRecord.body``
(an unparsed string) and has no OTLP route into ``default/ai.raw.openai.compliance_logs``.
``POST /logs/v1/singles`` parses each entry's ``text`` as JSON, which gives the
``$d.stream`` / ``$d.data.*`` shape the drawer queries, and a TCO policy on the entries'
subsystem (``constants.log_sub``) routes them into that dataset.

``SIM_CODEX_COMPLIANCE_LOG_TARGETS`` lists the destination teams, comma-separated, as
``<KEY_ENV>@<ingress URL>``. ``KEY_ENV`` names the environment variable that holds the
team's Send-Your-Data key, so no key sits in the list itself::

    CORALOGIX_PRIVATE_KEY_US2@https://ingress.us2.coralogix.com
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

import requests

log = logging.getLogger("sim.codex_compliance")

TARGETS_ENV = "SIM_CODEX_COMPLIANCE_LOG_TARGETS"
SINGLES_PATH = "/logs/v1/singles"
# The API takes 2 MB per request; a record is about 1.2 KB, so a batch stays under 1 MB.
BATCH_RECORDS = 500

_ATTEMPTS = 3
_BACKOFF_S = 1.0
_RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class LogSender(Protocol):
    name: str

    def send(self, entries: list[dict[str, Any]]) -> bool: ...


@dataclass(frozen=True)
class LogTarget:
    name: str  # KEY_ENV: names the target in the sim's own logs
    url: str
    key: str


def targets_from_env() -> list[LogTarget]:
    """Parse ``SIM_CODEX_COMPLIANCE_LOG_TARGETS``; a target without a key is skipped."""
    targets: list[LogTarget] = []
    for position, item in enumerate(os.environ.get(TARGETS_ENV, "").split(","), start=1):
        item = item.strip()
        if not item:
            continue
        key_env, sep, base = item.partition("@")
        key_env, base = key_env.strip(), base.strip().rstrip("/")
        # Only the URL is logged: a key pasted in place of KEY_ENV must not reach the logs.
        if not sep or not key_env or not base:
            log.error("%s: target %d is not <KEY_ENV>@<ingress URL>, skipped", TARGETS_ENV, position)
            continue
        key = os.environ.get(key_env, "").strip()
        if not key:
            log.warning("%s: no key for target %d (%s), skipped", TARGETS_ENV, position, base)
            continue
        targets.append(LogTarget(name=key_env, url=base + SINGLES_PATH, key=key))
    return targets


class RestLogSender:
    """Posts batches of log entries to one team's REST logs endpoint."""

    def __init__(self, target: LogTarget, *, timeout_s: float = 30.0) -> None:
        self.name = target.name
        self.url = target.url
        self.timeout_s = timeout_s
        self.headers = {
            "Authorization": f"Bearer {target.key}",
            "Content-Type": "application/json",
        }
        self._session = requests.Session()

    def send(self, entries: list[dict[str, Any]]) -> bool:
        """POST one batch; ``True`` once the gateway accepted it."""
        body = json.dumps(entries, separators=(",", ":")).encode()
        reason = ""
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                resp = self._session.post(
                    self.url, data=body, headers=self.headers, timeout=self.timeout_s
                )
            except requests.RequestException as exc:
                reason = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code < 300:
                    return True
                reason = f"HTTP {resp.status_code} {resp.text[:200]}"
                if resp.status_code not in _RETRY_STATUS:
                    break
            if attempt < _ATTEMPTS:
                time.sleep(_BACKOFF_S * attempt)
        log.error("codex compliance raw log -> %s (%s) failed: %s", self.name, self.url, reason)
        return False
