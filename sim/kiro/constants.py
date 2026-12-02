"""Kiro users, clients, models and tools, with the label values real Kiro sends.

Shapes: Kiro docs (monitor-and-track/user-activity/opentelemetry) and the live kiro-tests tenant.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from sim.common.env import _env_int

PROFILE_ID_DEFAULT = "MOCKKIRO01"
ACCOUNT_ID_DEFAULT = "111122223333"

CLIENT_VERSIONS = {
    "KIRO_IDE": ("1.4.215", "1.5.3"),
    "KIRO_CLI": ("3.5.0", "3.6.2"),
    "KIRO_WEB": ("2026.11.2",),
    "KIRO_CREW": ("1.0.3",),
    "PLUGIN": ("0.4.1",),
}

# Credits per message.
MODELS = {
    "auto": 0.12,
    "claude-sonnet-4.5": 0.3,
    "claude-opus-4.5": 0.9,
    "claude-haiku-4.5": 0.05,
}

# Tool name -> (kind, MCP server or None, error rate, average ms).
TOOLS = {
    "execute_bash": ("BUILTIN", None, 0.08, 2400),
    "fs_read": ("BUILTIN", None, 0.01, 30),
    "fs_write": ("BUILTIN", None, 0.02, 45),
    "code": ("BUILTIN", None, 0.03, 120),
    "knowledge": ("BUILTIN", None, 0.0, 15),
    "web_fetch": ("BUILTIN", None, 0.2, 800),
    "web_search": ("BUILTIN", None, 0.05, 1200),
    "mcp_github_create_pull_request": ("MCP", "github", 0.06, 1500),
    "mcp_github_search_code": ("MCP", "github", 0.03, 900),
    "mcp_jira_get_issue": ("MCP", "jira", 0.1, 600),
    "mcp_postgres_query": ("MCP", "postgres", 0.15, 350),
    "mcp_coralogix_query_logs": ("MCP", "coralogix", 0.04, 2100),
    # A skill load is a call to disclose_context with kind SKILL.
    "disclose_context": ("SKILL", None, 0.0, 10),
}
ERROR_TYPES = ("TIMEOUT", "TOOL_ERROR", "PERMISSION_DENIED")

SEAT_PRICE_USD = {"PRO": 20, "PRO_PLUS": 40, "PRO_MAX": 100, "POWER": 200, "POOLING": 20}
CREDIT_USD = 0.04
UNLIMITED = 999_999
CYCLE_DAYS = 30

BUILTIN = ("execute_bash", "fs_read", "fs_write", "code", "knowledge")
WEB = ("web_fetch", "web_search")
GITHUB = ("mcp_github_create_pull_request", "mcp_github_search_code")


@dataclass(frozen=True)
class Persona:
    clients: dict[str, float]  # client -> weight
    tier: str
    limit: int
    level: float  # chance of activity on a weekday
    msgs: int  # messages on an active day
    models: dict[str, float]
    modes: dict[str, float]
    tools: tuple[str, ...]
    overage: bool = False
    # Active days inside the repeating CYCLE_DAYS cycle (UTC day number % CYCLE_DAYS).
    cycle_start: int = 0
    cycle_end: int = 29


# One persona per roster row, in roster order (sim.common.identity).
PERSONAS: tuple[Persona, ...] = (
    Persona({"KIRO_IDE": 3, "KIRO_CLI": 1}, "POWER", 10_000, 0.9, 140,
            {"claude-sonnet-4.5": 5, "claude-opus-4.5": 2, "auto": 1}, {"VIBE": 3, "SPEC": 2, "AUTONOMOUS": 1},
            BUILTIN + WEB + GITHUB + ("mcp_postgres_query", "disclose_context"), overage=True),
    Persona({"KIRO_CLI": 1}, "PRO_PLUS", 2_000, 0.85, 90,
            {"auto": 3, "claude-sonnet-4.5": 2}, {"VIBE": 4, "PLAN": 1},
            BUILTIN + GITHUB + ("mcp_coralogix_query_logs",)),
    Persona({"KIRO_IDE": 1}, "PRO", 1_000, 0.7, 60,
            {"auto": 4, "claude-haiku-4.5": 1}, {"VIBE": 3, "SPEC": 1}, BUILTIN + WEB, overage=True),
    Persona({"KIRO_IDE": 2, "KIRO_WEB": 1}, "PRO_MAX", 5_000, 0.8, 110,
            {"claude-sonnet-4.5": 3, "claude-opus-4.5": 1}, {"SPEC": 3, "VIBE": 2, "QUICK_SPEC": 1},
            BUILTIN + ("mcp_jira_get_issue", "disclose_context")),
    Persona({"KIRO_CLI": 2, "KIRO_CREW": 1}, "POOLING", UNLIMITED, 0.75, 80,
            {"auto": 2, "claude-sonnet-4.5": 2}, {"AUTONOMOUS": 2, "VIBE": 2},
            BUILTIN + GITHUB + ("mcp_postgres_query",)),
    Persona({"KIRO_IDE": 1}, "POOLING", UNLIMITED, 0.6, 45, {"auto": 1}, {"VIBE": 1}, BUILTIN),
    Persona({"PLUGIN": 2, "KIRO_IDE": 1}, "PRO", 1_000, 0.65, 50,
            {"claude-haiku-4.5": 2, "auto": 2}, {"VIBE": 2, "BUG_FIX": 1}, BUILTIN + ("mcp_jira_get_issue",)),
    Persona({"KIRO_CLI": 1}, "POWER", 10_000, 0.9, 170,
            {"claude-opus-4.5": 3, "claude-sonnet-4.5": 2}, {"AUTONOMOUS": 3, "SPEC": 1},
            BUILTIN + WEB + GITHUB + ("mcp_coralogix_query_logs", "mcp_postgres_query", "disclose_context"),
            overage=True),
    Persona({"KIRO_WEB": 1}, "PRO", 1_000, 0.5, 30, {"auto": 1}, {"VIBE": 1}, ("knowledge",) + WEB),
    Persona({"KIRO_IDE": 2, "KIRO_CLI": 1}, "PRO_PLUS", 2_000, 0.7, 75,
            {"claude-sonnet-4.5": 2, "auto": 1}, {"SPEC": 2, "VIBE": 2, "PLAN": 1}, BUILTIN + GITHUB),
    # Go quiet: active in the first part of each cycle only.
    Persona({"KIRO_IDE": 1}, "PRO_PLUS", 2_000, 0.7, 60, {"auto": 1}, {"VIBE": 1}, BUILTIN,
            cycle_start=0, cycle_end=13),
    Persona({"KIRO_CLI": 1}, "PRO", 1_000, 0.6, 40, {"claude-sonnet-4.5": 1}, {"VIBE": 1}, BUILTIN + WEB,
            cycle_start=2, cycle_end=11),
    # Join late in each cycle: kiro_user_new on the first day.
    Persona({"KIRO_IDE": 1}, "PRO", 1_000, 0.9, 35,
            {"auto": 2, "claude-haiku-4.5": 1}, {"VIBE": 2, "SPEC": 1}, BUILTIN, cycle_start=24),
    Persona({"KIRO_CLI": 1, "KIRO_CREW": 1}, "PRO_MAX", 5_000, 0.9, 90,
            {"claude-sonnet-4.5": 2, "claude-opus-4.5": 1}, {"AUTONOMOUS": 2, "SPEC": 1},
            BUILTIN + GITHUB + ("disclose_context",), cycle_start=26),
    Persona({"PLUGIN": 1}, "POOLING", UNLIMITED, 0.55, 25, {"auto": 1}, {"VIBE": 1},
            ("fs_read", "code", "knowledge")),
)


def profile_id() -> str:
    return os.environ.get("SIM_KIRO_PROFILE_ID", "").strip() or PROFILE_ID_DEFAULT


def account_id() -> str:
    return os.environ.get("SIM_KIRO_ACCOUNT_ID", "").strip() or ACCOUNT_ID_DEFAULT


def daily_minute_utc() -> int:
    """Kiro sends the previous UTC day at 00:30 UTC."""
    return _env_int("SIM_KIRO_DAILY_MINUTE_UTC", 30) % 1440


def window_sec() -> int:
    """How long a batch stays exposed: one or two scrapes at the 60s scrape interval."""
    return max(30, min(600, _env_int("SIM_KIRO_WINDOW_SEC", 90)))
