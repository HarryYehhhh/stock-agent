"""python -m agent.trace list CLI (ADR-0013)."""

from __future__ import annotations

import json

from agent.db.backend import get_backend
from agent.trace import __main__ as trace_main


def _run(argv: list[str]) -> int:
    parser = trace_main.build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


def test_list_prints_table_for_saved_traces(local_store, capsys):
    get_backend().save_trace(
        {
            "chat_id": "111",
            "ts": "2026-07-29T00:00:00+00:00",
            "trace_id": "abc",
            "user_message": "AAPL 財報什麼時候",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [],
            "iterations": 1,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "usage_by_iteration": [{"prompt": 10, "completion": 5}],
            "total_ms": 100,
            "outcome": "completed",
            "reply_char_count": 20,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    exit_code = _run(["list"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "abc" in out
    assert "111" in out
    assert "completed" in out
    assert "AAPL 財報什麼時候" in out


def test_list_truncates_multiline_user_message_preview(local_store, capsys):
    get_backend().save_trace(
        {
            "chat_id": "111",
            "ts": "2026-07-29T00:00:00+00:00",
            "trace_id": "multi123",
            "user_message": "第一行問題\n第二行很長很長很長很長很長很長很長很長很長",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [],
            "iterations": 1,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "usage_by_iteration": [{"prompt": 10, "completion": 5}],
            "total_ms": 100,
            "outcome": "completed",
            "reply_char_count": 20,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    exit_code = _run(["list"])
    out = capsys.readouterr().out
    assert exit_code == 0
    lines = out.strip().splitlines()
    assert len(lines) == 2  # header + 1 row (no embedded newline splitting the row)
    assert "multi123" in lines[1]
    assert "..." in lines[1]


def test_list_empty_prints_placeholder(local_store, capsys):
    exit_code = _run(["list"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "no traces" in out


def test_list_json_outputs_full_record(local_store, capsys):
    get_backend().save_trace(
        {
            "chat_id": "111",
            "ts": "2026-07-29T00:00:00+00:00",
            "trace_id": "abc",
            "user_message": "AAPL 財報什麼時候",
            "fast_path": False,
            "playbook_hits": [{"source": "earnings#x", "score": 5.0}],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [],
            "iterations": 1,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "usage_by_iteration": [{"prompt": 10, "completion": 5}],
            "total_ms": 100,
            "outcome": "completed",
            "reply_char_count": 20,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    _run(["list", "--json"])

    out = capsys.readouterr().out
    records = json.loads(out)
    assert len(records) == 1
    assert records[0]["trace_id"] == "abc"
    assert records[0]["playbook_hits"] == [{"source": "earnings#x", "score": 5.0}]


def test_list_chat_id_filter(local_store, capsys):
    backend = get_backend()
    for chat_id, trace_id in (("111", "a"), ("222", "b")):
        backend.save_trace(
            {
                "chat_id": chat_id,
                "ts": "2026-07-29T00:00:00+00:00",
                "trace_id": trace_id,
                "user_message": "test",
                "fast_path": False,
                "playbook_hits": [],
                "history_msg_count": 0,
                "history_char_count": 0,
                "tools": [],
                "iterations": 1,
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "usage_by_iteration": [],
                "total_ms": 0,
                "outcome": "completed",
                "reply_char_count": 0,
                "model": "openai/gpt-oss-120b",
                "ttl": 1234567890,
                "bucket": "trace",
            }
        )

    _run(["list", "--chat-id", "111", "--json"])

    out = capsys.readouterr().out
    records = json.loads(out)
    assert len(records) == 1
    assert records[0]["chat_id"] == "111"


# --- python -m agent.trace show ---


def _rich_trace(trace_id: str = "rcpt001", chat_id: str = "111", ts: str = "2026-07-29T02:00:00+00:00") -> dict:
    return {
        "chat_id": chat_id,
        "ts": ts,
        "trace_id": trace_id,
        "user_message": "AAPL 最近新聞跟股價如何？",
        "fast_path": False,
        "playbook_hits": [{"source": "stock-news#個股新聞", "score": 7.35}],
        "history_msg_count": 2,
        "history_char_count": 30,
        "tools": [
            {
                "iteration": 1,
                "name": "get_stock_news",
                "args": '{"symbol": "AAPL"}',
                "duration_ms": 180,
                "result_type": "dict",
                "result_size": 1,
                "ok": True,
                "published_dates": ["2026-07-28"],
                "evidence_preview": [
                    {
                        "published_at": "2026-07-28",
                        "source": "Reuters",
                        "headline": "Apple launches next-gen AI silicon",
                    }
                ],
            },
            {
                "iteration": 1,
                "name": "get_quote",
                "args": '{"symbol": "AAPL"}',
                "duration_ms": 95,
                "result_type": "dict",
                "result_size": 8,
                "ok": True,
                "summary_preview": "AAPL price=213.25 (+1.31%)",
            },
        ],
        "iterations": 3,
        "usage": {"prompt_tokens": 700, "completion_tokens": 120, "total_tokens": 820},
        "usage_by_iteration": [
            {"iteration": 1, "duration_ms": 420, "prompt": 300, "completion": 40, "action": "tool_calls"},
            {
                "iteration": 2,
                "duration_ms": 150,
                "prompt": 0,
                "completion": 0,
                "action": "error",
                "event": "tool_use_failed",
                "status_code": 400,
                "error": "invalid args",
            },
            {"iteration": 3, "duration_ms": 510, "prompt": 400, "completion": 80, "action": "final_reply"},
        ],
        "total_ms": 1355,
        "outcome": "completed",
        "reply": "蘋果股價收在 213.25 美元，並發表新一代 AI 晶片。",
        "reply_char_count": 24,
        "model": "openai/gpt-oss-120b",
        "ttl": 1234567890,
        "bucket": "trace",
    }


def test_show_by_trace_id_renders_harbor_receipt_timeline(local_store, capsys):
    get_backend().save_trace(_rich_trace())

    exit_code = _run(["show", "rcpt001"])

    out = capsys.readouterr().out
    assert exit_code == 0
    # Header with Taipei time (+08:00 -> 10:00) & UTC time
    assert "rcpt001" in out
    assert "2026-07-29 10:00" in out
    assert "2026-07-29T02:00:00+00:00" in out
    assert "completed" in out
    assert "1355ms" in out
    # User & Route
    assert "AAPL 最近新聞跟股價如何？" in out
    assert "stock-news#個股新聞" in out
    assert "2 msgs" in out
    # Timeline in order: iteration 1 -> tool calls -> iteration 2 error -> iteration 3 final
    idx_iter1 = out.index("#1 LLM")
    idx_news = out.index("get_stock_news")
    idx_ev = out.index("[2026-07-28] Reuters: Apple launches next-gen AI silicon")
    idx_quote = out.index("get_quote")
    idx_iter2 = out.index("#2 LLM")
    idx_iter3 = out.index("#3 LLM")
    assert idx_iter1 < idx_news < idx_ev < idx_quote < idx_iter2 < idx_iter3
    assert "AAPL price=213.25 (+1.31%)" in out
    assert "tool_use_failed" in out
    assert "400" in out
    # Full reply
    assert "蘋果股價收在 213.25 美元，並發表新一代 AI 晶片。" in out


def test_show_latest_and_chat_id_filter(local_store, capsys):
    backend = get_backend()
    backend.save_trace(_rich_trace(trace_id="older", chat_id="111", ts="2026-07-28T00:00:00+00:00"))
    backend.save_trace(
        {
            "chat_id": "__market_summary__",
            "ts": "2026-07-29T02:00:00+00:00",
            "trace_id": "ms-cache-1",
            "user_message": "market_summary(days_back=1)",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [
                {
                    "iteration": 1,
                    "name": "select_news",
                    "args": '{"days_back": 1}',
                    "duration_ms": 12,
                    "result_type": "dict",
                    "result_size": 1,
                    "ok": True,
                    "date_range": "2026-07-29",
                    "evidence_preview": [
                        {
                            "symbol": "NVDA",
                            "published_at": "2026-07-29",
                            "source": "Bloomberg",
                            "headline": "Nvidia AI server demand accelerates",
                        }
                    ],
                }
            ],
            "iterations": 0,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "usage_by_iteration": [],
            "total_ms": 15,
            "outcome": "cache_hit",
            "reply": "每日科技股摘要（快取命中）",
            "reply_char_count": 13,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    # --latest without chat_id gets newest global trace (market_summary cache_hit with iterations=0)
    assert _run(["show", "--latest"]) == 0
    out = capsys.readouterr().out
    assert "ms-cache-1" in out
    assert "cache_hit" in out
    assert "select_news" in out
    assert "[2026-07-29] [NVDA] Bloomberg: Nvidia AI server demand accelerates" in out
    assert "每日科技股摘要（快取命中）" in out

    # --latest with --chat-id scopes to 111
    assert _run(["show", "--latest", "--chat-id", "111"]) == 0
    out_scoped = capsys.readouterr().out
    assert "older" in out_scoped
    assert "ms-cache-1" not in out_scoped


def test_show_legacy_trace_without_reply_degrades_gracefully(local_store, capsys):
    get_backend().save_trace(
        {
            "chat_id": "111",
            "ts": "2026-07-20T00:00:00+00:00",
            "trace_id": "legacy01",
            "user_message": "舊查詢",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [],
            "iterations": 1,
            "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
            "usage_by_iteration": [{"prompt": 100, "completion": 30}],
            "total_ms": 400,
            "outcome": "completed",
            "reply_char_count": 77,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    assert _run(["show", "legacy01"]) == 0
    out = capsys.readouterr().out
    assert "#1 LLM" in out
    assert "100→30 tok" in out
    assert "（舊版 trace 未記錄回覆全文，reply_char_count=77）" in out


def test_show_json_outputs_valid_json(local_store, capsys):
    get_backend().save_trace(_rich_trace(trace_id="json01"))

    assert _run(["show", "json01", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["trace_id"] == "json01"
    assert parsed["reply"] == "蘋果股價收在 213.25 美元，並發表新一代 AI 晶片。"
    assert len(parsed["tools"]) == 2


def test_show_error_cases_return_nonzero(local_store, capsys):
    # Nonexistent trace_id -> exit 1
    assert _run(["show", "does-not-exist"]) == 1
    assert capsys.readouterr().err

    # --latest on empty DB -> exit 1
    assert _run(["show", "--latest"]) == 1
    assert capsys.readouterr().err

    # Neither trace_id nor --latest -> exit 2
    assert _run(["show"]) == 2
    assert capsys.readouterr().err

    # Both trace_id and --latest -> exit 2
    assert _run(["show", "abc", "--latest"]) == 2
    assert capsys.readouterr().err
