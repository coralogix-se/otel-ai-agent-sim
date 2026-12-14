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

from sim.codex_compliance import rest_logs
from sim.codex_compliance.rest_logs import LogTarget, RestLogSender, targets_from_env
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


class _CaptureSender:
    """Stands in for one destination team's REST logs endpoint."""

    name = "capture"

    def __init__(self, *, accept: bool = True) -> None:
        self.accept = accept
        self.entries: list[dict] = []

    def send(self, entries: list[dict]) -> bool:
        if not self.accept:
            return False
        self.entries.extend(entries)
        return True


def _bodies(capture: _CaptureSender) -> list[dict]:
    """What the gateway parses into ``$d``: each entry's ``text``."""
    return [json.loads(e["text"]) for e in capture.entries]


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


def _sim_with_logs() -> tuple[CodexComplianceSim, _CaptureSender, bytes]:
    capture = _CaptureSender()
    registry = CollectorRegistry()
    sim = CodexComplianceSim(registry=registry, log_senders=[capture])
    sim.emit_cycle()  # the constructor stays offline; the first cycle sends the log
    return sim, capture, generate_latest(registry)


def test_every_metric_session_has_drawer_events_with_matching_tokens() -> None:
    _, capture, payload = _sim_with_logs()
    bodies = _bodies(capture)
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
    bodies = _bodies(capture)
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
        b["data"]["event_details"] for b in _bodies(capture) if b["stream"] == CODEX_CONTENT_STREAM
    ]
    assert any(c.get("prompt_text") for c in content)
    assert any(c.get("response_text") for c in content)


def test_sessions_log_once_and_restarts_rebuild_the_same_ids() -> None:
    sim, capture, _ = _sim_with_logs()
    first = len(capture.entries)
    sim.emit_cycle()
    assert len(capture.entries) == first, "a session's events must not repeat in one process"

    _, again, _ = _sim_with_logs()
    ids_a = sorted(b["data"]["event_id"] for b in _bodies(capture))
    ids_b = sorted(b["data"]["event_id"] for b in _bodies(again))
    assert ids_a == ids_b


def test_raw_log_entries_carry_a_subsystem_of_their_own() -> None:
    """A TCO policy routes the log subsystem to the Compliance dataset: nothing else may use it."""
    sim, capture, _ = _sim_with_logs()
    assert sim.log_sub != sim.cx_sub
    assert f'cx_subsystem_name="{sim.log_sub}"' not in generate_latest(sim.registry).decode()
    for entry in capture.entries:
        assert entry["applicationName"] == sim.cx_app
        assert entry["subsystemName"] == sim.log_sub
        assert int(entry["hiResTimestamp"]) > 0
    for body in _bodies(capture):
        assert set(body) == {"stream", "data", "resource"}
        assert body["resource"]["attributes"]["cx.subsystem.name"] == sim.log_sub


def test_refused_batch_stays_pending_for_that_target_only() -> None:
    healthy, down = _CaptureSender(), _CaptureSender(accept=False)
    sim = CodexComplianceSim(registry=CollectorRegistry(), log_senders=[healthy, down])
    sim.emit_cycle()
    delivered = len(healthy.entries)
    assert delivered and not down.entries

    down.accept = True
    sim.emit_cycle()
    assert len(healthy.entries) == delivered, "the healthy target must not get repeats"
    ids = lambda c: sorted(b["data"]["event_id"] for b in _bodies(c))  # noqa: E731
    assert ids(down) == ids(healthy)


class _Response:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


class _StubSession:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes, dict]] = []

    def post(self, url, *, data, headers, timeout):  # noqa: ANN001, ANN201
        self.calls.append((url, data, headers))
        return self.responses.pop(0)


def test_rest_sender_posts_to_singles_with_the_team_key(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(rest_logs, "_BACKOFF_S", 0)
    monkeypatch.setenv("SIM_CODEX_COMPLIANCE_LOG_TARGETS", "KEY_A@https://ingress.a.example/, KEY_B@https://ingress.b.example")
    monkeypatch.setenv("KEY_A", "key-a")
    monkeypatch.delenv("KEY_B", raising=False)
    targets = targets_from_env()
    # KEY_B is unset, so its target is skipped instead of sending without auth.
    assert targets == [LogTarget("KEY_A", "https://ingress.a.example/logs/v1/singles", "key-a")]

    sender = RestLogSender(targets[0])
    sender._session = stub = _StubSession([_Response(503), _Response(204)])
    entries = [{"subsystemName": "s", "text": "{}"}]
    assert sender.send(entries) is True, "a 5xx is retried"
    url, data, headers = stub.calls[-1]
    assert url == "https://ingress.a.example/logs/v1/singles"
    assert headers["Authorization"] == "Bearer key-a"
    assert json.loads(data) == entries

    sender._session = stub = _StubSession([_Response(403, "forbidden")])
    assert sender.send(entries) is False
    assert len(stub.calls) == 1, "a client error is not retried"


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
