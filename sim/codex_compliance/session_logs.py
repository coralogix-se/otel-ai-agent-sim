"""Raw Compliance log records behind the Codex session drawer.

The drawer (cx-web-workspace ``codex-session-drawer-queries.ts``) reads
``default/ai.raw.openai.compliance_logs`` streams:

- ``openai.compliance.codex``: one record per event. ``$d.data.event_id``,
  ``.principal.id`` (workspace), ``.actor.{user_id,user_email,type}``, ``.client_id``,
  ``.event_details.{detail_type, session_id, turn_id, model, tool_name, tool_type,
  status, call_id, reasoning_effort, token_usage.*}``.
- ``openai.compliance.codex_content``: the prompt / answer text, keyed by the same
  ``session_id`` and ``turn_id``.

``session_id`` is the id ``openai_compliance_codex_session_tokens_total`` carries, so the
Most Expensive Sessions row opens onto these events. Token counts follow ``/logs``
semantics: ``input_tokens`` includes ``cached_input_tokens``, ``output_tokens`` includes
``reasoning_output_tokens``. Everything is derived from ``session_id``, so a restart
rebuilds the same event ids and the drawer's dedupe drops the repeats.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from dataclasses import dataclass
from typing import Any

CODEX_STREAM = "openai.compliance.codex"
CODEX_CONTENT_STREAM = "openai.compliance.codex_content"

PROMPT_SENT = "PROMPT_SENT"
PROMPT_RESPONSE_RECEIVED = "PROMPT_RESPONSE_RECEIVED"
TOOL_CALL_SUGGESTED = "TOOL_CALL_SUGGESTED"
TOOL_CALL_COMPLETED = "TOOL_CALL_COMPLETED"

BUILTIN_TOOLS: tuple[str, ...] = ("shell", "apply_patch", "read_file", "grep", "web_search")
MCP_TOOLS: tuple[str, ...] = (
    "mcp__github__get_pull_request",
    "mcp__github__create_pull_request",
    "mcp__linear__get_issue",
)
BRANCHES: tuple[str, ...] = ("main", "develop", "feature/codex-sim", "fix/flaky-test")

PROMPTS: tuple[str, ...] = (
    "Fix the failing unit test in the exporter module.",
    "Add retry with backoff to the HTTP client.",
    "Refactor the config loader to read env overrides.",
    "Explain why the build is slow and suggest a fix.",
    "Write tests for the session cost calculation.",
    "Open a PR with the lint fixes.",
    "Find where the token counter overflows.",
)
ANSWERS: tuple[str, ...] = (
    "I updated the module and the tests pass locally.",
    "Done. The change is in one file; I ran the suite.",
    "The root cause is a missing await; I fixed it and added a test.",
    "I read the relevant files and applied a patch.",
    "Opened the PR and linked the issue.",
)


@dataclass(frozen=True)
class SessionLogPlan:
    """What the metrics already say about one session; the events must agree with it."""

    session_id: str
    user_id: str
    user_email: str
    workspace_id: str
    model: str
    reasoning_effort: str
    client_id: str
    input_tokens: int  # inclusive of cached
    cached_input_tokens: int
    output_tokens: int  # inclusive of reasoning
    reasoning_output_tokens: int
    turns: int


def session_rng(session_id: str, salt: str = "") -> random.Random:
    digest = hashlib.sha256(f"codex-session-log:{salt}:{session_id}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def session_branch(session_id: str) -> str:
    return session_rng(session_id, "branch").choice(BRANCHES)


def _event_id(session_id: str, seq: int, kind: str) -> str:
    digest = hashlib.sha256(f"{session_id}:{seq}:{kind}".encode()).hexdigest()
    return str(uuid.UUID(digest[:32]))


def _split(total: int, parts: int, rng: random.Random) -> list[int]:
    """Split ``total`` into ``parts`` non-negative ints that sum to it exactly."""
    if parts <= 0:
        return []
    weights = [rng.uniform(0.5, 1.5) for _ in range(parts)]
    wsum = sum(weights)
    out = [int(total * w / wsum) for w in weights]
    out[-1] += total - sum(out)
    return out


def build_session_records(
    plan: SessionLogPlan, *, end_ns: int, max_turns: int = 6
) -> list[tuple[str, dict[str, Any], int]]:
    """Return ``(stream, data, timestamp_ns)`` for every event of the session, oldest first.

    The session ends at ``end_ns``; turns are a few minutes apart.
    """
    rng = session_rng(plan.session_id)
    turns = max(1, min(plan.turns, max_turns))

    # Requests per turn: 1 + number of tool rounds (0–2).
    rounds = [rng.choice((0, 1, 1, 2)) for _ in range(turns)]
    n_responses = sum(r + 1 for r in rounds)
    inputs = _split(plan.input_tokens, n_responses, rng)
    outputs = _split(plan.output_tokens, n_responses, rng)
    # Subsets per response: cached ⊂ input, reasoning ⊂ output, at the session's ratios.
    cache_ratio = min(plan.cached_input_tokens, plan.input_tokens) / max(1, plan.input_tokens)
    reason_ratio = min(plan.reasoning_output_tokens, plan.output_tokens) / max(1, plan.output_tokens)
    cacheds = [int(v * cache_ratio) for v in inputs]
    reasonings = [int(v * reason_ratio) for v in outputs]

    # Lay events on a relative ms timeline, then shift so the last lands at end_ns.
    events: list[tuple[int, str, dict[str, Any]]] = []
    t_ms = 0
    seq = 0
    resp_idx = 0

    def codex_event(detail: dict[str, Any]) -> dict[str, Any]:
        nonlocal seq
        seq += 1
        return {
            "event_id": _event_id(plan.session_id, seq, detail["detail_type"]),
            "event_type": "CODEX_LOG",
            "client_id": plan.client_id,
            "workspace_id": plan.workspace_id,
            "principal": {"id": plan.workspace_id, "type": "WORKSPACE"},
            "actor": {
                "type": "ACCOUNT_USER",
                "user_id": plan.user_id,
                "user_email": plan.user_email,
            },
            "event_details": {"session_id": plan.session_id, **detail},
        }

    def content_event(turn_id: str, field: str, text: str) -> dict[str, Any]:
        nonlocal seq
        seq += 1
        return {
            "event_id": _event_id(plan.session_id, seq, field),
            "client_id": plan.client_id,
            "workspace_id": plan.workspace_id,
            "principal": {"id": plan.workspace_id, "type": "WORKSPACE"},
            "actor": {
                "type": "ACCOUNT_USER",
                "user_id": plan.user_id,
                "user_email": plan.user_email,
            },
            "event_details": {
                "session_id": plan.session_id,
                "turn_id": turn_id,
                field: text,
            },
        }

    for turn_idx in range(turns):
        turn_id = f"{plan.session_id}-t{turn_idx + 1}"
        prompt = rng.choice(PROMPTS)
        events.append((t_ms, CODEX_CONTENT_STREAM, content_event(turn_id, "prompt_text", prompt)))
        for round_idx in range(rounds[turn_idx] + 1):
            events.append(
                (
                    t_ms,
                    CODEX_STREAM,
                    codex_event(
                        {
                            "detail_type": PROMPT_SENT,
                            "turn_id": turn_id,
                            "model": plan.model,
                            "reasoning_effort": plan.reasoning_effort,
                        }
                    ),
                )
            )
            t_ms += rng.randint(2_000, 25_000)
            ok = rng.random() > 0.03
            events.append(
                (
                    t_ms,
                    CODEX_STREAM,
                    codex_event(
                        {
                            "detail_type": PROMPT_RESPONSE_RECEIVED,
                            "turn_id": turn_id,
                            "model": plan.model,
                            "reasoning_effort": plan.reasoning_effort,
                            "status": "completed" if ok else "incomplete",
                            "token_usage": {
                                "input_tokens": inputs[resp_idx],
                                "cached_input_tokens": cacheds[resp_idx],
                                "output_tokens": outputs[resp_idx],
                                "reasoning_output_tokens": reasonings[resp_idx],
                            },
                        }
                    ),
                )
            )
            resp_idx += 1
            if round_idx == rounds[turn_idx]:
                break
            # The response asked for a tool; it runs before the next request.
            tool = rng.choice(MCP_TOOLS) if rng.random() < 0.25 else rng.choice(BUILTIN_TOOLS)
            call_id = f"call_{_event_id(plan.session_id, seq, tool)[:12]}"
            tool_type = "mcp" if tool.startswith("mcp__") else "function"
            t_ms += rng.randint(200, 1_500)
            events.append(
                (
                    t_ms,
                    CODEX_STREAM,
                    codex_event(
                        {
                            "detail_type": TOOL_CALL_SUGGESTED,
                            "turn_id": turn_id,
                            "model": plan.model,
                            "tool_name": tool,
                            "tool_type": tool_type,
                            "call_id": call_id,
                        }
                    ),
                )
            )
            t_ms += rng.randint(500, 20_000)
            events.append(
                (
                    t_ms,
                    CODEX_STREAM,
                    codex_event(
                        {
                            "detail_type": TOOL_CALL_COMPLETED,
                            "turn_id": turn_id,
                            "tool_name": tool,
                            "tool_type": tool_type,
                            "call_id": call_id,
                            "status": "completed" if rng.random() > 0.1 else "failed",
                        }
                    ),
                )
            )
            t_ms += rng.randint(100, 800)
        events.append(
            (t_ms, CODEX_CONTENT_STREAM, content_event(turn_id, "response_text", rng.choice(ANSWERS)))
        )
        t_ms += rng.randint(30_000, 240_000)  # the user reads, then prompts again

    last_ms = events[-1][0]
    return [
        (stream, data, end_ns - (last_ms - rel_ms) * 1_000_000)
        for rel_ms, stream, data in events
    ]
