from __future__ import annotations

from datetime import datetime, timezone

from prometheus_client import CollectorRegistry, generate_latest

from sim.codex_compliance.runtime import CodexComplianceSim


def _series_names(text: bytes) -> set[str]:
    names: set[str] = set()
    for line in text.decode().splitlines():
        if not line or line.startswith("#"):
            continue
        names.add(line.split("{", 1)[0].split(" ", 1)[0])
    return names


def test_codex_compliance_emit_cycle_creates_required_families() -> None:
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry)
    sim.emit_cycle(now=datetime(2026, 11, 8, 18, 0, tzinfo=timezone.utc))
    payload = generate_latest(registry)
    names = _series_names(payload)
    required = {
        "openai_compliance_events_total",
        "openai_compliance_codex_environments_total",
        "openai_compliance_remote_control_devices_by_user",
        "openai_compliance_fanout_sweep_users",
        "openai_compliance_source_ips_by_user",
        "openai_compliance_access_geo_total",
        "openai_compliance_user_state",
        "openai_compliance_user_identity",
        "openai_compliance_log_feed_lag_seconds",
        "openai_analytics_codex_credits",
        "openai_analytics_codex_cost_usd",
        "openai_analytics_codex_threads",
        "openai_analytics_codex_client_credits",
        "openai_analytics_codex_client_uncached_text_input_tokens",
        "openai_analytics_codex_client_cached_text_input_tokens",
        "openai_analytics_codex_client_text_output_tokens",
        "openai_analytics_codex_pr_reviews",
        "openai_compliance_codex_tokens_total",
        "openai_compliance_codex_session_tokens_total",
        "openai_compliance_codex_session_turns_total",
        "openai_compliance_codex_tool_calls_total",
        "codex_session_repo_info",
        "codex_turn_e2e_duration_ms_count",
    }
    missing = required - names
    assert not missing, missing
    body = payload.decode()
    assert 'event_type="CODEX_LOG"' in body
    assert 'event_type="CODEX_SECURITY_LOG"' in body
    assert 'sub_event_type="PROPOSED_PATCH_PR_CREATED"' in body
    assert 'share_settings="organization"' in body or 'share_settings="workspace"' in body
    assert 'family="remote_control_clients"' in body
    assert 'client_id="CODEX_CLI"' in body
    assert "openai_analytics_codex_client_credits{" in body


# --- Raw Compliance log behind the Codex session drawer -------------------------------

import json
from collections import defaultdict

from sim.codex_compliance.session_logs import (
    CODEX_CONTENT_STREAM,
    CODEX_STREAM,
    PROMPT_RESPONSE_RECEIVED,
    PROMPT_SENT,
    TOOL_CALL_COMPLETED,
    TOOL_CALL_SUGGESTED,
    SessionLogPlan,
    build_session_records,
)


class _CaptureLogger:
    def __init__(self) -> None:
        self.records: list = []

    def emit(self, record) -> None:  # noqa: ANN001
        self.records.append(record)


def _metric_sessions(payload: bytes) -> dict[str, dict[str, float]]:
    """session_id -> {token_type: value} from openai_compliance_codex_session_tokens_total."""
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for line in payload.decode().splitlines():
        if not line.startswith("openai_compliance_codex_session_tokens_total{"):
            continue
        labels, value = line.rsplit(" ", 1)
        parts = dict(
            kv.split("=", 1) for kv in labels[labels.index("{") + 1 : -1].split(",")
        )
        sid = parts["session_id"].strip('"')
        out[sid][parts["token_type"].strip('"')] = float(value)
    return out


def _sim_with_logs() -> tuple[CodexComplianceSim, _CaptureLogger, bytes]:
    capture = _CaptureLogger()
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry, logger=capture)
    return sim, capture, generate_latest(registry)


def test_every_metric_session_has_drawer_events_with_matching_tokens() -> None:
    _, capture, payload = _sim_with_logs()
    bodies = [json.loads(r.body) for r in capture.records]
    assert {b["stream"] for b in bodies} == {CODEX_STREAM, CODEX_CONTENT_STREAM}

    metric = _metric_sessions(payload)
    events = defaultdict(list)
    for b in bodies:
        if b["stream"] == CODEX_STREAM:
            events[b["data"]["event_details"]["session_id"]].append(b["data"])
    # The Most Expensive Sessions row id must open onto events.
    assert set(metric) == set(events)

    for sid, rows in events.items():
        responses = [
            r["event_details"] for r in rows
            if r["event_details"]["detail_type"] == PROMPT_RESPONSE_RECEIVED
        ]
        tin = sum(r["token_usage"]["input_tokens"] for r in responses)
        tout = sum(r["token_usage"]["output_tokens"] for r in responses)
        assert tin == metric[sid]["input"]
        assert tout == metric[sid]["output"]
        for r in responses:
            u = r["token_usage"]
            assert 0 <= u["cached_input_tokens"] <= u["input_tokens"]
            assert 0 <= u["reasoning_output_tokens"] <= u["output_tokens"]


def test_codex_event_fields_match_drawer_queries() -> None:
    sim, capture, _ = _sim_with_logs()
    seat_by_id = {s.user_id: s for s in sim.seats}
    bodies = [json.loads(r.body) for r in capture.records]
    codex = [b["data"] for b in bodies if b["stream"] == CODEX_STREAM]
    types = {d["event_details"]["detail_type"] for d in codex}
    assert types == {PROMPT_SENT, PROMPT_RESPONSE_RECEIVED, TOOL_CALL_SUGGESTED, TOOL_CALL_COMPLETED}
    for d in codex:
        assert d["event_id"]
        assert d["principal"]["id"] == d["workspace_id"]
        seat = seat_by_id[d["actor"]["user_id"]]
        assert d["actor"]["user_email"] == seat.email
        assert d["event_details"]["turn_id"]
    # Event ids are unique, so the drawer's dedupe keeps every step.
    ids = [b["data"]["event_id"] for b in bodies]
    assert len(ids) == len(set(ids))

    # Every completion answers a suggestion of the same session.
    suggested = {
        (d["event_details"]["session_id"], d["event_details"]["call_id"])
        for d in codex if d["event_details"]["detail_type"] == TOOL_CALL_SUGGESTED
    }
    completed = {
        (d["event_details"]["session_id"], d["event_details"]["call_id"])
        for d in codex if d["event_details"]["detail_type"] == TOOL_CALL_COMPLETED
    }
    assert completed == suggested
    # MCP names parse as mcp__<server>__<tool> (orgMcpTools / parseCodexMcpTool).
    assert any(d["event_details"].get("tool_name", "").startswith("mcp__") for d in codex)


def test_content_stream_carries_prompt_and_answer_text() -> None:
    _, capture, _ = _sim_with_logs()
    content = [
        json.loads(r.body)["data"]["event_details"]
        for r in capture.records
        if json.loads(r.body)["stream"] == CODEX_CONTENT_STREAM
    ]
    assert any(c.get("prompt_text") for c in content)
    assert any(c.get("response_text") for c in content)


def test_sessions_log_once_and_restarts_rebuild_the_same_ids() -> None:
    sim, capture, _ = _sim_with_logs()
    first = len(capture.records)
    sim.emit_cycle()
    assert len(capture.records) == first, "a session's events must not repeat in one process"

    _, again, _ = _sim_with_logs()
    ids_a = sorted(json.loads(r.body)["data"]["event_id"] for r in capture.records)
    ids_b = sorted(json.loads(r.body)["data"]["event_id"] for r in again.records)
    assert ids_a == ids_b


def test_session_timeline_ends_at_emit_time_in_order() -> None:
    plan = SessionLogPlan(
        session_id="sess-x", user_id="user-1", user_email="a@b.c", workspace_id="ws",
        model="gpt-5-codex", reasoning_effort="high", client_id="CODEX_CLI",
        input_tokens=10_000, cached_input_tokens=7_000, output_tokens=2_000,
        reasoning_output_tokens=300, turns=40,
    )
    end_ns = 1_800_000_000_000_000_000
    recs = build_session_records(plan, end_ns=end_ns, max_turns=6)
    ts = [t for _, _, t in recs]
    assert ts == sorted(ts) and ts[-1] == end_ns
    turns = {d["event_details"]["turn_id"] for s, d, _ in recs if s == CODEX_STREAM}
    assert len(turns) == 6


def test_branch_gauge_per_session() -> None:
    _, _, payload = _sim_with_logs()
    body = payload.decode()
    assert "codex_session_branch_info{" in body
    branch_sessions = {
        line.split('session_id="', 1)[1].split('"', 1)[0]
        for line in body.splitlines()
        if line.startswith("codex_session_branch_info{")
    }
    assert branch_sessions == set(_metric_sessions(payload))


def test_gateway_logger_posts_internal_bulk_with_routing_headers(monkeypatch) -> None:
    from sim.common.openai_compliance_gateway import (
        ENTITY_TYPE,
        SOURCE_INTEGRATION_TYPE,
        GatewayComplianceLogger,
    )

    posted: list[tuple[str, dict[str, str], bytes]] = []

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b""

    def fake_urlopen(req, timeout=0):  # noqa: ANN001
        posted.append((req.full_url, dict(req.headers), req.data))
        return _Resp()

    monkeypatch.setattr(
        "sim.common.openai_compliance_gateway.urllib.request.urlopen", fake_urlopen
    )
    sink = GatewayComplianceLogger(
        base_url="http://logs-gateway:8080",
        api_key="test-key",
        application_name="openai-integration",
        subsystem_name="codex-compliance-sim",
        batch_size=10,
    )

    class _Rec:
        def __init__(self, body: str, ts: int) -> None:
            self.body = body
            self.timestamp = ts

    sink.emit(_Rec('{"stream":"openai.compliance.codex","data":{"event_id":"e1"}}', 1_700_000_000_000_000_000))
    sink.force_flush()
    assert len(posted) == 1
    url, headers, data = posted[0]
    assert url.endswith("/internal/logs/v1/bulk")
    # urllib lower-cases header names
    headers_l = {k.lower(): v for k, v in headers.items()}
    assert headers_l["cx-source-integration-type"] == SOURCE_INTEGRATION_TYPE
    assert headers_l["cx-entity-type"] == ENTITY_TYPE
    assert "Bearer test-key" in headers_l["authorization"]
    body = json.loads(data.decode())
    assert body["applicationName"] == "openai-integration"
    assert len(body["logEntries"]) == 1
    assert body["logEntries"][0]["hiResTimestamp"] == "1700000000000000000"
    assert "openai.compliance.codex" in body["logEntries"][0]["text"]
