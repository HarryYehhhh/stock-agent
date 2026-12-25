"""Unit tests for earnings reminder full-lifecycle Trace instrumentation (Part A).

Covers AC-1, AC-2, AC-3:
- sync_earnings() 4 outcomes (sync_completed, sync_empty, sync_partial_error, sync_error)
- _notify_local() 5 outcomes (notify_no_earnings, notify_already_notified,
  notify_completed, notify_partial_error, notify_error)
- Secret masking (Finnhub token=, Telegram bot token), payload bounds, save_trace failure isolation
- Moto DynamoDB round-trip and CLI `agent.trace list/show` compatibility
"""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock

import pytest

from agent import agent as agent_module
from agent import scheduler_handler
from agent.db.backend import get_backend
from agent.db.subscribers import subscribe
from agent.db.watchlist import add_to_watchlist
from agent.scheduler_handler import EARNINGS_REMINDER_TRACE_CHAT_ID
from agent.time_utils import taipei_today
from agent.trace.__main__ import main as trace_cli_main

TARGET_DATE = taipei_today().isoformat()


def _seed_earnings(symbols: list[str], target_date: str = TARGET_DATE) -> None:
    get_backend().upsert_earnings_calendar(
        [
            {
                "symbol": symbol,
                "date": target_date,
                "hour": "amc",
                "epsEstimate": 1.5,
                "revenueEstimate": 90_000_000_000,
            }
            for symbol in symbols
        ]
    )


def _earnings_traces() -> list[dict]:
    return get_backend().list_traces(chat_id=EARNINGS_REMINDER_TRACE_CHAT_ID, limit=20)


# ---------------------------------------------------------------------------
# AC-1: sync_earnings() — 4 outcomes
# ---------------------------------------------------------------------------


def test_sync_earnings_trace_completed(local_store, monkeypatch):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    add_to_watchlist("111", "NVDA")

    def fake_fetch(_d1, _d2, symbol):
        return [{"symbol": symbol, "date": TARGET_DATE}]

    monkeypatch.setattr(scheduler_handler, "get_earnings_calendar", fake_fetch)

    failed = scheduler_handler.sync_earnings()

    assert failed == []
    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["chat_id"] == EARNINGS_REMINDER_TRACE_CHAT_ID
    assert tr["outcome"] == "sync_completed"
    assert tr["user_message"] == "sync_earnings(days=30)"
    assert tr["fast_path"] is False
    assert tr["iterations"] == 0
    assert tr["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert tr["usage_by_iteration"] == []

    tool_names = [t["name"] for t in tr["tools"]]
    assert tool_names == [
        "load_watchlist_symbols",
        "fetch_earnings_calendar",
        "cleanup_stale_earnings",
    ]
    assert all(t["ok"] is True for t in tr["tools"])
    assert tr["tools"][0]["result_size"] == 2
    assert tr["tools"][1]["result_size"] == 2
    assert tr["tools"][2]["result_size"] == 2
    assert "ok=2/2, rows=2" in tr["tools"][1]["summary_preview"]
    assert "cleaned=2/2" in tr["tools"][2]["summary_preview"]


def test_sync_earnings_trace_empty(local_store):
    failed = scheduler_handler.sync_earnings()

    assert failed == []
    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["outcome"] == "sync_empty"
    assert [t["name"] for t in tr["tools"]] == ["load_watchlist_symbols"]
    assert tr["tools"][0]["ok"] is True
    assert tr["tools"][0]["result_size"] == 0


def test_sync_earnings_trace_partial_error_fetch_masks_token(local_store, monkeypatch):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    add_to_watchlist("111", "NVDA")

    def flaky(_d1, _d2, symbol):
        if symbol == "NVDA":
            raise RuntimeError(
                "GET https://finnhub.io/api/v1/calendar/earnings?symbol=NVDA&token=SECRET_FINNHUB_999 failed"
            )
        return [{"symbol": symbol, "date": TARGET_DATE}]

    monkeypatch.setattr(scheduler_handler, "get_earnings_calendar", flaky)

    failed = scheduler_handler.sync_earnings()

    assert failed == ["NVDA"]
    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["outcome"] == "sync_partial_error"
    assert [t["name"] for t in tr["tools"]] == [
        "load_watchlist_symbols",
        "fetch_earnings_calendar",
        "cleanup_stale_earnings",
    ]
    assert tr["tools"][1]["ok"] is False
    assert "token=***" in tr["tools"][1]["error"]
    assert "SECRET_FINNHUB_999" not in json.dumps(tr, ensure_ascii=False)
    assert tr["tools"][2]["ok"] is True
    assert "cleaned=1/1" in tr["tools"][2]["summary_preview"]


def test_sync_earnings_trace_partial_error_cleanup_preserves_return_contract(
    local_store, monkeypatch
):
    subscribe("111")
    add_to_watchlist("111", "AAPL")

    monkeypatch.setattr(
        scheduler_handler, "get_earnings_calendar", MagicMock(return_value=[])
    )
    monkeypatch.setattr(
        get_backend(),
        "delete_earnings_calendar_except",
        MagicMock(side_effect=RuntimeError("cleanup db timeout")),
    )

    failed = scheduler_handler.sync_earnings()

    # Contract: cleanup failure does NOT enter sync_earnings()'s return list
    assert failed == []
    tr = _earnings_traces()[0]
    assert tr["outcome"] == "sync_partial_error"
    assert tr["tools"][1]["ok"] is True
    assert tr["tools"][2]["ok"] is False
    assert "cleanup db timeout" in tr["tools"][2]["error"]


def test_sync_earnings_trace_sync_error_reraises_original(local_store, monkeypatch):
    monkeypatch.setattr(
        get_backend(),
        "get_active_watchlist_symbols",
        MagicMock(side_effect=RuntimeError("ddb access denied token=TOP_SECRET")),
    )

    with pytest.raises(RuntimeError, match="ddb access denied"):
        scheduler_handler.sync_earnings()

    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["outcome"] == "sync_error"
    assert [t["name"] for t in tr["tools"]] == ["load_watchlist_symbols"]
    assert tr["tools"][0]["ok"] is False
    assert "TOP_SECRET" not in json.dumps(tr, ensure_ascii=False)
    assert "token=***" in tr["tools"][0]["error"]


# ---------------------------------------------------------------------------
# AC-2: _notify_local() — 5 outcomes
# ---------------------------------------------------------------------------


def test_notify_local_trace_no_earnings(local_store):
    scheduler_handler._notify_local(TARGET_DATE)

    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["outcome"] == "notify_no_earnings"
    assert tr["user_message"] == f"notify_earnings(date={TARGET_DATE})"
    assert [t["name"] for t in tr["tools"]] == ["query_watchlist_earnings"]
    assert tr["tools"][0]["ok"] is True
    assert tr["tools"][0]["result_size"] == 0


def test_notify_local_trace_completed_and_already_notified_and_signature(
    local_store, monkeypatch
):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    _seed_earnings(["AAPL"])

    call_args_seen = []

    def strict_two_arg_agent(prompt, history):
        call_args_seen.append((prompt, history))
        return "*AAPL* 前瞻摘要"

    monkeypatch.setattr(scheduler_handler, "run_agent", strict_two_arg_agent)
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())
    monkeypatch.setattr(
        scheduler_handler,
        "get_stock_news",
        MagicMock(return_value=[{"headline": "Apple launches M5", "summary": "Fast chip."}]),
    )

    scheduler_handler._notify_local(TARGET_DATE)

    assert len(call_args_seen) == 1
    assert call_args_seen[0][1] == []

    traces = _earnings_traces()
    assert len(traces) == 1
    tr = traces[0]
    assert tr["outcome"] == "notify_completed"
    assert [t["name"] for t in tr["tools"]] == [
        "query_watchlist_earnings",
        "check_unnotified",
        "fetch_company_news",
        "generate_company_summaries",
        "push_earnings_notifications",
    ]
    assert all(t["ok"] is True for t in tr["tools"])
    assert "stale=False" in tr["tools"][0]["summary_preview"]
    assert "pending_subscribers=1/1" in tr["tools"][1]["summary_preview"]
    assert "ok=1/1, items=1" in tr["tools"][2]["summary_preview"]
    assert "cache_hit=0, generated=1, fallback=0" in tr["tools"][3]["summary_preview"]
    assert "sent=1/1, failed=0" in tr["tools"][4]["summary_preview"]

    # Second run -> notify_already_notified
    scheduler_handler._notify_local(TARGET_DATE)
    traces = _earnings_traces()
    assert len(traces) == 2
    latest = traces[0]
    assert latest["outcome"] == "notify_already_notified"
    assert [t["name"] for t in latest["tools"]] == [
        "query_watchlist_earnings",
        "check_unnotified",
    ]
    assert "pending_subscribers=0/1, already_notified=1" in latest["tools"][1]["summary_preview"]


def test_notify_local_trace_cache_hit_skips_news_fetch(local_store, monkeypatch):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    _seed_earnings(["AAPL"])
    get_backend().upsert_company_summary("AAPL", TARGET_DATE, "*AAPL* 已快取摘要")

    fake_agent = MagicMock()
    fake_news = MagicMock()
    monkeypatch.setattr(scheduler_handler, "run_agent", fake_agent)
    monkeypatch.setattr(scheduler_handler, "get_stock_news", fake_news)
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())

    scheduler_handler._notify_local(TARGET_DATE)

    fake_agent.assert_not_called()
    fake_news.assert_not_called()
    tr = _earnings_traces()[0]
    assert tr["outcome"] == "notify_completed"
    assert [t["name"] for t in tr["tools"]] == [
        "query_watchlist_earnings",
        "check_unnotified",
        "generate_company_summaries",
        "push_earnings_notifications",
    ]
    assert "cache_hit=1, generated=0, fallback=0" in tr["tools"][2]["summary_preview"]


def test_notify_local_trace_stale_and_news_failure_graceful(local_store, monkeypatch):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    _seed_earnings(["AAPL"])
    with sqlite3.connect(local_store) as conn:
        conn.execute(
            "UPDATE earnings_calendar SET updated_at = '2020-01-01T00:00:00+00:00'"
        )

    monkeypatch.setattr(
        scheduler_handler,
        "get_stock_news",
        MagicMock(side_effect=RuntimeError("finnhub err token=NEWS_SECRET_123")),
    )
    monkeypatch.setattr(scheduler_handler, "run_agent", MagicMock(return_value="*AAPL* 摘要"))
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())

    scheduler_handler._notify_local(TARGET_DATE)

    tr = _earnings_traces()[0]
    assert tr["outcome"] == "notify_completed"
    assert "stale=True" in tr["tools"][0]["summary_preview"]
    news_tool = next(t for t in tr["tools"] if t["name"] == "fetch_company_news")
    assert news_tool["ok"] is False
    assert "token=***" in news_tool["error"]
    assert "NEWS_SECRET_123" not in json.dumps(tr, ensure_ascii=False)


@pytest.mark.parametrize("mode", ["exception", "non_cacheable_fallback"])
def test_notify_local_trace_partial_error_on_summary_fallback(
    local_store, monkeypatch, mode
):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    _seed_earnings(["AAPL"])
    monkeypatch.setattr(scheduler_handler, "get_stock_news", MagicMock(return_value=[]))
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())

    if mode == "exception":
        monkeypatch.setattr(
            scheduler_handler,
            "run_agent",
            MagicMock(side_effect=RuntimeError("groq timeout token=GROQ_TOK_77")),
        )
    else:
        monkeypatch.setattr(
            scheduler_handler,
            "run_agent",
            MagicMock(return_value=agent_module.GROQ_ERROR_MESSAGE),
        )

    scheduler_handler._notify_local(TARGET_DATE)

    tr = _earnings_traces()[0]
    assert tr["outcome"] == "notify_partial_error"
    summary_tool = next(t for t in tr["tools"] if t["name"] == "generate_company_summaries")
    assert summary_tool["ok"] is False
    assert "fallback=1" in summary_tool["summary_preview"]
    assert summary_tool["error"]
    assert "GROQ_TOK_77" not in json.dumps(tr, ensure_ascii=False)


def test_notify_local_trace_partial_error_on_push_failure_masks_bot_token(
    local_store, monkeypatch
):
    subscribe("111")
    subscribe("222")
    add_to_watchlist("111", "AAPL")
    add_to_watchlist("222", "AAPL")
    _seed_earnings(["AAPL"])
    get_backend().upsert_company_summary("AAPL", TARGET_DATE, "*AAPL* 摘要")

    def flaky_send(chat_id, _body):
        if chat_id == "111":
            raise RuntimeError(
                "POST https://api.telegram.org/bot123456:SUPER_BOT_SECRET/sendMessage 403 Forbidden"
            )

    monkeypatch.setattr(scheduler_handler, "send_message", flaky_send)

    scheduler_handler._notify_local(TARGET_DATE)

    tr = _earnings_traces()[0]
    assert tr["outcome"] == "notify_partial_error"
    push_tool = next(t for t in tr["tools"] if t["name"] == "push_earnings_notifications")
    assert push_tool["ok"] is False
    assert "sent=1/2, failed=1" in push_tool["summary_preview"]
    assert "SUPER_BOT_SECRET" not in json.dumps(tr, ensure_ascii=False)
    assert "api.telegram.org/bot***/sendMessage" in push_tool["error"]


@pytest.mark.parametrize(
    "failing_method,expected_tool",
    [
        ("get_watchlist_earnings_for_date", "query_watchlist_earnings"),
        ("unnotified_symbols", "check_unnotified"),
        ("mark_notified", "push_earnings_notifications"),
    ],
)
def test_notify_local_trace_notify_error_reraises(
    local_store, monkeypatch, failing_method, expected_tool
):
    subscribe("111")
    add_to_watchlist("111", "AAPL")
    _seed_earnings(["AAPL"])
    get_backend().upsert_company_summary("AAPL", TARGET_DATE, "*AAPL* 摘要")
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())
    monkeypatch.setattr(
        get_backend(),
        failing_method,
        MagicMock(side_effect=RuntimeError(f"{failing_method} db exploded")),
    )

    with pytest.raises(RuntimeError, match="db exploded"):
        scheduler_handler._notify_local(TARGET_DATE)

    tr = _earnings_traces()[0]
    assert tr["outcome"] == "notify_error"
    assert tr["tools"][-1]["name"] == expected_tool
    assert tr["tools"][-1]["ok"] is False
    assert "db exploded" in tr["tools"][-1]["error"]


# ---------------------------------------------------------------------------
# AC-3: save_trace isolation, payload limits, moto DynamoDB round-trip & CLI
# ---------------------------------------------------------------------------


def test_save_trace_failure_is_isolated(local_store, monkeypatch):
    subscribe("111")
    add_to_watchlist("111", "AAPL")

    monkeypatch.setattr(
        scheduler_handler,
        "get_earnings_calendar",
        MagicMock(return_value=[{"symbol": "AAPL", "date": TARGET_DATE}]),
    )
    fake_send = MagicMock()
    monkeypatch.setattr(scheduler_handler, "send_message", fake_send)
    monkeypatch.setattr(
        get_backend(), "save_trace", MagicMock(side_effect=RuntimeError("trace disk full"))
    )

    assert scheduler_handler.sync_earnings() == []
    _seed_earnings(["AAPL"])
    get_backend().upsert_company_summary("AAPL", TARGET_DATE, "*AAPL* 摘要")
    scheduler_handler._notify_local(TARGET_DATE)
    fake_send.assert_called_once()


def test_dynamodb_round_trip_payload_bounds_and_cli(aws, monkeypatch, capsys):
    subscribe("111")
    add_to_watchlist("111", "AAPL")

    def fake_fetch(_d1, _d2, symbol):
        rows = [
            {
                "symbol": symbol,
                "date": TARGET_DATE,
                "hour": "amc",
                "epsEstimate": 1.6,
                "revenueEstimate": 91_000_000_000,
            }
        ]
        get_backend().upsert_earnings_calendar(rows)
        return rows

    monkeypatch.setattr(scheduler_handler, "get_earnings_calendar", fake_fetch)
    monkeypatch.setattr(scheduler_handler, "get_stock_news", MagicMock(return_value=[]))
    monkeypatch.setattr(scheduler_handler, "run_agent", MagicMock(return_value="*AAPL* 摘要"))
    monkeypatch.setattr(scheduler_handler, "send_message", MagicMock())

    assert scheduler_handler.sync_earnings() == []
    scheduler_handler._notify_local(TARGET_DATE)

    traces = _earnings_traces()
    assert len(traces) == 2
    notify_trace, sync_trace = traces[0], traces[1]
    assert notify_trace["outcome"] == "notify_completed"
    assert sync_trace["outcome"] == "sync_completed"
    assert notify_trace["ts"] >= sync_trace["ts"]

    for tr in traces:
        raw = json.dumps(tr, ensure_ascii=False)
        assert len(raw.encode("utf-8")) < 10_000
        assert len(tr["reply"]) <= agent_module.TRACE_MAX_REPLY_CHARS
        for tool in tr["tools"]:
            if "summary_preview" in tool:
                assert len(tool["summary_preview"]) <= agent_module.TRACE_MAX_SUMMARY_PREVIEW_CHARS
            if "error" in tool:
                assert len(tool["error"]) <= agent_module.TRACE_MAX_ERROR_CHARS

    # Verify CLI `list` and `show` work unmodified
    assert trace_cli_main(["list", "--chat-id", EARNINGS_REMINDER_TRACE_CHAT_ID]) == 0
    list_out = capsys.readouterr().out
    assert "notify_completed" in list_out
    assert "sync_completed" in list_out

    assert (
        trace_cli_main(
            ["show", notify_trace["trace_id"], "--chat-id", EARNINGS_REMINDER_TRACE_CHAT_ID]
        )
        == 0
    )
    show_out = capsys.readouterr().out
    assert f"Trace Receipt: {notify_trace['trace_id']}" in show_out
    assert "push_earnings_notifications" in show_out
