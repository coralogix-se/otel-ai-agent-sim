from __future__ import annotations

import json
from datetime import datetime, timezone

from prometheus_client import CollectorRegistry, generate_latest

from sim.chatgpt_enterprise.runtime import (
    COSTS_SERVICE_NAME,
    COSTS_STREAM,
    ChatGPTEnterpriseSim,
    _sku_model_label,
)


class _CaptureLogger:
    def __init__(self) -> None:
        self.records: list = []

    def emit(self, record) -> None:
        self.records.append(record)


def _series_names(text: bytes) -> set[str]:
    names: set[str] = set()
    for line in text.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        names.add(line.split("{", 1)[0].split(" ", 1)[0])
    return names


def test_chatgpt_enterprise_emit_cycle_covers_dashboard_and_posture() -> None:
    registry = CollectorRegistry()
    sim = ChatGPTEnterpriseSim(registry=registry)
    sim.emit_cycle(now=datetime(2026, 11, 8, 18, 0, tzinfo=timezone.utc))
    payload = generate_latest(registry)
    names = _series_names(payload)
    required = {
        # ChatGPT dashboard
        "openai_compliance_costs_credits",
        "openai_compliance_costs_usd",
        "openai_compliance_costs_tokens",
        "openai_compliance_events_total",
        "openai_compliance_connector_calls_total",
        "openai_compliance_user_state",
        "openai_compliance_invites_total",
        "openai_compliance_user_identity",
        "openai_compliance_gpts_total",
        "openai_compliance_projects_total",
        "openai_compliance_plugins_total",
        "openai_compliance_agents_total",
        "openai_compliance_skills_total",
        "openai_compliance_users_total",
        "openai_compliance_log_feed_lag_seconds",
        # Compliance posture
        "openai_compliance_automations_total",
        "openai_compliance_library_files_by_user",
        "openai_compliance_library_bytes_by_user",
        "openai_compliance_recordings_total",
        "openai_compliance_memories_users_total",
        "openai_compliance_remote_control_devices_by_user",
        "openai_compliance_remote_control_clients_total",
        "openai_compliance_remote_control_environments_total",
        "openai_compliance_fanout_sweep_users",
        "openai_administration_admin_key_info",
        "openai_administration_project_api_key_info",
    }
    missing = required - names
    assert not missing, missing
    body = payload.decode()
    assert 'event_type="CONVERSATION_MESSAGE"' in body
    assert 'product="ChatGPT"' in body
    assert 'product="Work"' in body
    assert 'product="codex"' not in body
    assert 'family="automations"' in body
    assert 'user_approvals_mode="never"' in body


def test_sku_model_label_matches_kb_style() -> None:
    assert _sku_model_label("gpt-6.1-sol") == "GPT-6.1 Sol"
    assert _sku_model_label("gpt-5.4") == "GPT-5.4"
    assert _sku_model_label("gpt-6-luna") == "GPT-6 Luna"


def test_chatgpt_enterprise_emits_kb_shaped_costs_logs() -> None:
    capture = _CaptureLogger()
    sim = ChatGPTEnterpriseSim(registry=CollectorRegistry(), logger=capture)
    sim.emit_cycle(now=datetime(2026, 11, 17, 16, 0, tzinfo=timezone.utc))
    assert capture.records, "expected openai.compliance.costs log records"
    bodies = [json.loads(r.body) for r in capture.records]
    assert all(b["stream"] == COSTS_STREAM for b in bodies)
    sample = bodies[0]
    assert sample["resource"]["attributes"]["service.name"] == COSTS_SERVICE_NAME
    assert sample["resource"]["attributes"]["cx.subsystem.name"] == "chatgpt-enterprise-sim"
    assert sample["resource"]["attributes"]["cx.dataset"] == "ai.compliance.openai"
    assert sample["resource"]["attributes"]["cx.integration.source.type"] == "openai_integration"
    payload = sample["data"]["payload"]
    assert payload["product"] != "codex"
    assert payload["identity"]["user_id"].startswith("user-")
    billing = payload["measures"]["billing"]
    assert len(billing) == 5
    skus = [b["sku"] for b in billing]
    assert skus[0].endswith(" - Cache Writes - 12hr")
    assert skus[1].endswith(" - Cache Writes")
    assert skus[2].endswith(" - Cached Input")
    assert skus[3].endswith(" - Input")
    assert skus[4].endswith(" - Output")
    assert skus[3].startswith("GPT-")
    assert "Gpt " not in skus[3]
    user_ids = {b["data"]["payload"]["identity"]["user_id"] for b in bodies}
    assert len(user_ids) >= 2
