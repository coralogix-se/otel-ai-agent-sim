"""Kiro daily metrics and the AWS bill, exposed once per batch for the collector scrape.

Real Kiro sends one OTLP export per day, at 00:30 UTC, for the previous UTC day: one point per
user, client and day, stamped ``D 23:59:59.999 UTC`` with a ``date`` label. The AWS bill
(CloudWatch ``EstimatedCharges``) is a month-to-date total that updates about every 6 hours.

This collector keeps that volume: yesterday's samples are exposed only in a short window after
``SIM_KIRO_DAILY_MINUTE_UTC`` and the bill only in a short window every 6 hours, each with its
own timestamp. Values are seeded by user and date, so a restart or a second scrape in the window
gives the same samples. The sim does not backfill: history builds up one day at a time.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone

from prometheus_client.core import Metric
from prometheus_client.registry import Collector

from sim.common.env import _env_bool
from sim.common.identity import _CORALOGIX_TEAM_USERS
from sim.kiro.constants import (
    CLIENT_VERSIONS,
    CREDIT_USD,
    CYCLE_DAYS,
    ERROR_TYPES,
    MODELS,
    PERSONAS,
    SEAT_PRICE_USD,
    TOOLS,
    Persona,
    account_id,
    daily_minute_utc,
    profile_id,
    window_sec,
)

Sample = tuple[str, dict[str, str], float]
BILL_METRIC = "amazonaws_com_AWS_Billing_EstimatedCharges"


def users() -> list[tuple[dict[str, str], Persona]]:
    """The first len(PERSONAS) roster rows, so Kiro users are the other agents' users."""
    return list(zip(_CORALOGIX_TEAM_USERS, PERSONAS))


def day_samples(day: date) -> list[Sample]:
    out: list[Sample] = []
    for user, persona in users():
        out.extend(_user_day(user, persona, day))
    return out


def bill_usd(at: datetime) -> float:
    """Month-to-date bill at ``at``: a seat on each user's first active day of the month, plus overage."""
    total = 0.0
    day = at.date().replace(day=1)
    seated: set[str] = set()
    while day < at.date():
        for name, labels, value in day_samples(day):
            email = labels["kiro_user_email"]
            if email not in seated:
                seated.add(email)
                total += SEAT_PRICE_USD[labels["kiro_subscription_tier"]]
            if name == "kiro_daily_overage_credits_total":
                total += value * CREDIT_USD
        day += timedelta(days=1)
    return round(total, 2)


class KiroCollector(Collector):
    """Exposes a batch only inside its window; ``SIM_KIRO_SAMPLE_ALWAYS`` exposes both now (local runs)."""

    def collect(self) -> Iterator[Metric]:
        now = datetime.now(timezone.utc)
        always = _env_bool("SIM_KIRO_SAMPLE_ALWAYS", False)
        rows: list[tuple[str, dict[str, str], float, float]] = []
        if always or _in_daily_window(now):
            yesterday = now.date() - timedelta(days=1)
            # Real Kiro stamps end-of-day; Coralogix remote_write often drops samples
            # older than a few hours, so always-on (demo) uses ingest time while the
            # ``date`` label still names the previous UTC day.
            stamp = now.timestamp() if always else _day_end(yesterday)
            rows += [(n, lb, v, stamp) for n, lb, v in day_samples(yesterday)]
        if always or _in_bill_window(now):
            at = now.replace(hour=now.hour - now.hour % 6, minute=0, second=0, microsecond=0)
            bill_stamp = now.timestamp() if always else at.timestamp()
            rows.append((BILL_METRIC, _bill_labels(), bill_usd(at), bill_stamp))
        yield from _families(rows)


def _in_daily_window(now: datetime) -> bool:
    offset = (now.hour * 60 + now.minute - daily_minute_utc()) * 60 + now.second
    return 0 <= offset < window_sec()


def _in_bill_window(now: datetime) -> bool:
    return now.hour % 6 == 0 and now.minute * 60 + now.second < window_sec()


def _day_end(day: date) -> float:
    """D 23:59:59.999 UTC, in seconds."""
    return datetime.combine(day + timedelta(days=1), time(), timezone.utc).timestamp() - 0.001


def _families(rows: list[tuple[str, dict[str, str], float, float]]) -> Iterator[Metric]:
    by_name: dict[str, Metric] = {}
    for name, labels, value, stamp in rows:
        family = by_name.get(name)
        if family is None:
            family = by_name[name] = Metric(name, f"Kiro sim {name}", "gauge")
        family.add_sample(name, labels, value, timestamp=stamp)
    yield from by_name.values()


def _bill_labels() -> dict[str, str]:
    acct = account_id()
    return {
        "Namespace": "AWS/Billing",
        "MetricName": "EstimatedCharges",
        "ServiceName": "Kiro",
        "Currency": "USD",
        "quantile": "1",
        "account_id": acct,
        "cloud_account_id": acct,
        "cloud_provider": "aws",
        "cloud_region": "us-east-1",
    }


def _split(rng: random.Random, total: int, weights: dict[str, float]) -> dict[str, int]:
    """Split an integer total by jittered weights, keeping the sum exact."""
    if total <= 0 or not weights:
        return {}
    keys = list(weights)
    jittered = [weights[k] * rng.uniform(0.6, 1.4) for k in keys]
    whole = sum(jittered)
    parts = {k: int(total * w / whole) for k, w in zip(keys, jittered)}
    for k in rng.sample(keys, k=len(keys))[: total - sum(parts.values())]:
        parts[k] += 1
    return {k: v for k, v in parts.items() if v > 0}


def _user_day(user: dict[str, str], persona: Persona, day: date) -> list[Sample]:
    rng = random.Random(f"kiro|{user['user.email']}|{day.isoformat()}")
    pos = day.toordinal() % CYCLE_DAYS
    if not persona.cycle_start <= pos <= persona.cycle_end:
        return []
    if rng.random() > persona.level * (0.35 if day.weekday() >= 5 else 1.0):
        return []

    acct, profile = account_id(), profile_id()
    base = {
        "kiro_profile_id": profile,
        "kiro_profile_arn": f"arn:aws:codewhisperer:us-east-1:{acct}:profile/{profile}",
        "kiro_account_id": acct,
        "service_name": "kiro-enterprise",
        "telemetry_sdk_name": "opentelemetry",
        "telemetry_sdk_language": "java",
        "telemetry_sdk_version": "1.67.0",
        "kiro_user_id": user["user.account_uuid"],
        "kiro_user_email": user["user.email"],
        "kiro_user_new": "true" if persona.cycle_start > 0 and pos == persona.cycle_start else "false",
        "date": day.isoformat(),
        "kiro_subscription_tier": persona.tier,
        "kiro_usage_limit": str(persona.limit),
        "kiro_overage_enabled": "true" if persona.overage else "false",
    }
    out: list[Sample] = []
    clients = [c for c in persona.clients if rng.random() < 0.85] or [max(persona.clients, key=persona.clients.get)]
    msgs_total = max(1, int(persona.msgs * rng.uniform(0.4, 1.4)))
    for client, msgs in _split(rng, msgs_total, {c: persona.clients[c] for c in clients}).items():
        labels = {**base, "kiro_client_type": client}

        def add(name: str, value: float, **extra: str) -> None:
            out.append((name, {**labels, **extra}, float(value)))

        model_msgs = _split(rng, msgs, persona.models)
        model_credits = {m: round(n * MODELS[m] * rng.uniform(0.8, 1.2), 2) for m, n in model_msgs.items()}
        if rng.random() < 0.3:
            model_credits["unallocated"] = round(rng.uniform(0.05, 0.6), 2)
        credits = round(sum(model_credits.values()), 2)
        overage = round(credits * rng.uniform(0.2, 0.5), 2) if persona.overage and rng.random() < 0.4 else 0.0
        with_tools = int(msgs * rng.uniform(0.45, 0.85))

        add("kiro_daily_credits_total", credits)
        add("kiro_daily_overage_credits_total", overage)
        add("kiro_daily_messages__messages__total", msgs)
        add("kiro_daily_conversations__conversations__total", max(1, msgs // rng.randint(4, 9)))
        add("kiro_daily_requests_with_tools__requests__total", with_tools)
        add("kiro_daily_answers_cut_off__answers__total", rng.choice((0, 0, 0, 0, 1, 2)))
        add("kiro_daily_avg_response_ms", rng.randint(2_500, 18_000))
        for model, n in model_msgs.items():
            add("kiro_daily_model_messages__messages__total", n, kiro_model_name=model)
        for model, c in model_credits.items():
            add("kiro_daily_model_credits_total", c, kiro_model_name=model)
        versions = CLIENT_VERSIONS[client]
        for version in rng.sample(versions, k=rng.randint(1, len(versions))):
            add("kiro_daily_client_version_seen__versions__total", 1, kiro_client_version=version)

        calls = _split(rng, int(with_tools * rng.uniform(1.2, 3.0)), {t: rng.uniform(0.5, 3) for t in persona.tools})
        if calls:
            _tool_samples(rng, calls, persona, add)
    return out


def _tool_samples(rng: random.Random, calls: dict[str, int], persona: Persona, add) -> None:
    kinds: dict[str, int] = {}
    kind_ms: dict[str, float] = {}
    servers: dict[str, list[float]] = {}  # server -> [calls, errors, total ms]
    errors_total = 0
    for tool, n in calls.items():
        kind, server, err_rate, avg_ms = TOOLS[tool]
        errors = sum(rng.random() < err_rate for _ in range(n))
        ms = round(avg_ms * rng.uniform(0.6, 1.5), 1)
        errors_total += errors
        add("kiro_daily_tool_calls__calls__total", n + rng.randint(0, 2), kiro_tool_name=tool)
        add("kiro_daily_tool_calls_client__calls__total", n, kiro_tool_name=tool)
        if errors:
            add("kiro_daily_tool_errors_client__errors__total", errors, kiro_tool_name=tool)
        add("kiro_daily_tool_duration_ms_avg_client", ms, kiro_tool_name=tool)
        kinds[kind] = kinds.get(kind, 0) + n
        kind_ms[kind] = kind_ms.get(kind, 0.0) + ms * n
        if server:
            s = servers.setdefault(server, [0, 0, 0.0])
            s[0] += n
            s[1] += errors
            s[2] += ms * n
    for kind, n in kinds.items():
        add("kiro_daily_tool_calls_by_kind_client__calls__total", n, kiro_tool_kind=kind)
        add("kiro_daily_tool_duration_by_kind_ms_avg_client", round(kind_ms[kind] / n, 1), kiro_tool_kind=kind)
    for server, (n, errors, ms) in servers.items():
        add("kiro_daily_mcp_server_calls_client__calls__total", n, kiro_mcp_server=server)
        if errors:
            add("kiro_daily_mcp_server_errors_client__errors__total", errors, kiro_mcp_server=server)
        add("kiro_daily_mcp_server_duration_ms_avg_client", round(ms / n, 1), kiro_mcp_server=server)
    total = sum(calls.values())
    aborts = min(total - errors_total, rng.choice((0, 0, 1, 2)))
    faults = errors_total // 3
    for outcome, n in {
        "COMPLETED": total - errors_total - aborts,
        "ERROR": errors_total - faults,
        "FAULT": faults,
        "ABORT": aborts,
    }.items():
        if n:
            add("kiro_daily_tool_calls_by_outcome_client__calls__total", n, kiro_tool_outcome=outcome)
    for error_type, n in _split(rng, errors_total, {t: 1 for t in ERROR_TYPES}).items():
        add("kiro_daily_tool_errors_by_type_client__errors__total", n, kiro_error_type=error_type)
    for mode, n in _split(rng, total, persona.modes).items():
        add("kiro_daily_tool_calls_by_agent_mode_client__calls__total", n, kiro_tool_agent_mode=mode)
