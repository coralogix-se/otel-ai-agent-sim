from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import pytest

from sim.kiro import runtime
from sim.kiro.runtime import bill_usd, day_samples

DAYS = [date(2026, 11, 1) + timedelta(days=i) for i in range(30)]

DASHBOARD_METRICS = {
    "kiro_daily_credits_total",
    "kiro_daily_overage_credits_total",
    "kiro_daily_messages__messages__total",
    "kiro_daily_conversations__conversations__total",
    "kiro_daily_model_messages__messages__total",
    "kiro_daily_model_credits_total",
    "kiro_daily_requests_with_tools__requests__total",
    "kiro_daily_answers_cut_off__answers__total",
    "kiro_daily_avg_response_ms",
    "kiro_daily_client_version_seen__versions__total",
    "kiro_daily_tool_calls_client__calls__total",
    "kiro_daily_tool_errors_client__errors__total",
    "kiro_daily_tool_duration_ms_avg_client",
    "kiro_daily_tool_calls_by_kind_client__calls__total",
    "kiro_daily_tool_calls_by_agent_mode_client__calls__total",
    "kiro_daily_mcp_server_calls_client__calls__total",
    "kiro_daily_mcp_server_errors_client__errors__total",
    "kiro_daily_mcp_server_duration_ms_avg_client",
}


def _all_samples():
    return [s for d in DAYS for s in day_samples(d)]


def test_a_month_covers_every_dashboard_metric_and_client() -> None:
    samples = _all_samples()
    assert DASHBOARD_METRICS <= {name for name, _, _ in samples}
    assert {lb["kiro_client_type"] for _, lb, _ in samples} == {
        "KIRO_IDE", "KIRO_CLI", "KIRO_WEB", "KIRO_CREW", "PLUGIN",
    }
    assert any(lb["kiro_user_new"] == "true" for _, lb, _ in samples)


def test_same_user_and_day_give_the_same_samples() -> None:
    assert day_samples(DAYS[3]) == day_samples(DAYS[3])


def test_breakdowns_add_up_per_user_client_and_day() -> None:
    sums: dict[tuple, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for name, lb, value in _all_samples():
        key = (lb["kiro_user_email"], lb["kiro_client_type"], lb["date"])
        sums[key][name] += value
        if name == "kiro_daily_tool_calls_by_kind_client__calls__total" and lb["kiro_tool_kind"] == "MCP":
            sums[key]["mcp_kind"] += value
    for m in sums.values():
        assert m["kiro_daily_model_credits_total"] == pytest.approx(m["kiro_daily_credits_total"])
        assert m["kiro_daily_model_messages__messages__total"] == m["kiro_daily_messages__messages__total"]
        calls = m["kiro_daily_tool_calls_client__calls__total"]
        for breakdown in (
            "kiro_daily_tool_calls_by_kind_client__calls__total",
            "kiro_daily_tool_calls_by_outcome_client__calls__total",
            "kiro_daily_tool_calls_by_agent_mode_client__calls__total",
        ):
            assert m[breakdown] == calls
        assert m["kiro_daily_mcp_server_calls_client__calls__total"] == m["mcp_kind"]
        assert m["kiro_daily_tool_errors_client__errors__total"] <= calls


def test_bill_grows_through_the_month_and_resets_on_the_first() -> None:
    mid = bill_usd(datetime(2026, 11, 15, 6, tzinfo=timezone.utc))
    end = bill_usd(datetime(2026, 11, 30, 18, tzinfo=timezone.utc))
    assert 0 < mid <= end
    assert bill_usd(datetime(2026, 12, 1, 0, tzinfo=timezone.utc)) == 0


@pytest.mark.parametrize(
    ("hhmmss", "daily", "bill"),
    [
        ("00:30:00", True, False),
        ("00:31:29", True, False),
        ("00:31:30", False, False),
        ("00:29:59", False, False),
        ("06:00:30", False, True),
        ("07:00:00", False, False),
    ],
)
def test_batches_show_only_in_their_window(hhmmss: str, daily: bool, bill: bool) -> None:
    h, m, s = (int(x) for x in hhmmss.split(":"))
    now = datetime(2026, 12, 2, h, m, s, tzinfo=timezone.utc)
    assert runtime._in_daily_window(now) is daily
    assert runtime._in_bill_window(now) is bill


def test_a_day_is_stamped_at_its_last_millisecond() -> None:
    end = datetime.fromtimestamp(runtime._day_end(date(2026, 12, 1)), timezone.utc)
    assert end.isoformat(timespec="milliseconds") == "2026-12-01T23:59:59.999+00:00"
