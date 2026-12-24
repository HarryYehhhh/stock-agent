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
    assert "ts (UTC+8)" in out
    assert "llm_start (UTC+8)" in out
    assert "llm_ms" in out
    assert "2026-07-29 08:00:00" in out
    assert "abc" in out
    assert "111" in out
    assert "completed" in out
    assert "AAPL 財報什麼時候" in out


def test_list_formats_taipei_timestamp_aligned_and_displays_llm_ms(local_store, capsys):
    backend = get_backend()
    # 1. Multi-iteration trace with microseconds in UTC ts (2026-12-23T19:36:39.079196+00:00 -> 2026-12-24 03:36:39)
    #    LLM durations: 420 + 150 (retry error) + 510 = 1080ms
    backend.save_trace(
        _rich_trace(
            trace_id="rich-ms",
            chat_id="111",
            ts="2026-12-23T19:36:39.079196+00:00",
        )
    )
    # 2. Zero-iteration trace (cache_hit / fast_path / no_news) -> llm_ms = 0
    backend.save_trace(
        {
            "chat_id": "__market_summary__",
            "ts": "2026-12-23T18:00:00.123456+00:00",
            "trace_id": "zero-iter",
            "user_message": "market_summary(days_back=1)",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [],
            "iterations": 0,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "usage_by_iteration": [],
            "total_ms": 15,
            "outcome": "cache_hit",
            "reply": "cached",
            "reply_char_count": 6,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )
    # 3. Legacy trace with iterations=1 but no duration_ms -> llm_ms = "-"
    backend.save_trace(
        {
            "chat_id": "111",
            "ts": "2026-12-23T17:00:00+00:00",
            "trace_id": "legacy-ms",
            "user_message": "legacy query",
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
            "reply_char_count": 20,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    assert _run(["list"]) == 0
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 4  # header + 3 rows
    assert "ts (UTC+8)" in lines[0]
    assert "llm_start (UTC+8)" in lines[0]
    assert "llm_ms" in lines[0]

    # Row 1: rich-ms (Taipei ts 2026-12-24 03:36:39, llm_start 2026-12-24 03:36:40, llm_ms=1080)
    assert lines[1].startswith("2026-12-24 03:36:39  2026-12-24 03:36:40  rich-ms")
    assert ".079196" not in lines[1]
    assert "1080" in lines[1]
    assert "1355" in lines[1]

    # Row 2: zero-iter -> llm_start="-", llm_ms=0
    assert lines[2].startswith("2026-12-24 02:00:00  -                    zero-iter")
    assert "      0        15" in lines[2]

    # Row 3: legacy-ms -> llm_start="-", llm_ms="-"
    assert lines[3].startswith("2026-12-24 01:00:00  -                    legacy-ms")
    assert "      -       400" in lines[3]

    # --json still preserves raw UTC ISO8601 ts
    assert _run(["list", "--json"]) == 0
    records = json.loads(capsys.readouterr().out)
    assert records[0]["ts"] == "2026-12-23T19:36:39.079196+00:00"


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
            {
                "iteration": 1,
                "started_at": "2026-12-23T19:36:40.000000+00:00",
                "duration_ms": 420,
                "prompt": 300,
                "completion": 40,
                "action": "tool_calls",
            },
            {
                "iteration": 2,
                "started_at": "2026-12-23T19:36:41.000000+00:00",
                "duration_ms": 150,
                "prompt": 0,
                "completion": 0,
                "action": "error",
                "event": "tool_use_failed",
                "status_code": 400,
                "error": "invalid args",
            },
            {
                "iteration": 3,
                "started_at": "2026-12-23T19:36:42.000000+00:00",
                "duration_ms": 510,
                "prompt": 400,
                "completion": 80,
                "action": "final_reply",
            },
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
    assert "1355ms (LLM 1080ms)" in out
    # User & Route
    assert "AAPL 最近新聞跟股價如何？" in out
    assert "stock-news#個股新聞" in out
    assert "2 msgs" in out
    # Timeline in order: iteration 1 -> tool calls -> iteration 2 error -> iteration 3 final
    idx_iter1 = out.index("#1 LLM @ 2026-12-24 03:36:40")
    idx_news = out.index("get_stock_news")
    idx_ev = out.index("[2026-07-28] Reuters: Apple launches next-gen AI silicon")
    idx_quote = out.index("get_quote")
    idx_iter2 = out.index("#2 LLM ERROR @ 2026-12-24 03:36:41")
    idx_iter3 = out.index("#3 LLM @ 2026-12-24 03:36:42")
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
    assert "400ms (LLM -)" in out
    assert "#1 LLM (?ms | 100→30 tok)" in out
    assert "@" not in out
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


def test_total_llm_ms_and_list_ts_edge_cases():
    # Empty usage_by_iteration with iterations=0 -> 0
    assert trace_main._total_llm_ms({"iterations": 0, "usage_by_iteration": []}) == 0
    # Empty usage_by_iteration with iterations>0 -> None (legacy)
    assert trace_main._total_llm_ms({"iterations": 2, "usage_by_iteration": []}) is None
    # Bool duration_ms ignored, numeric summed
    assert (
        trace_main._total_llm_ms(
            {
                "iterations": 2,
                "usage_by_iteration": [
                    {"duration_ms": True},
                    {"duration_ms": 250},
                    {"duration_ms": 125.4},
                ],
            }
        )
        == 375
    )
    # Only bool duration_ms -> None
    assert (
        trace_main._total_llm_ms({"iterations": 1, "usage_by_iteration": [{"duration_ms": False}]})
        is None
    )
    # Unparseable / empty ts degrades cleanly
    assert trace_main._format_taipei_list_ts("") == "-"
    assert trace_main._format_taipei_list_ts(None) == "-"
    assert trace_main._format_taipei_list_ts("not-an-iso-timestamp-at-all") == "not-an-iso-timestam"

    # _first_llm_started_at edge cases
    assert trace_main._first_llm_started_at({"usage_by_iteration": []}) is None
    assert trace_main._first_llm_started_at({"usage_by_iteration": [{"prompt": 10}]}) is None
    assert (
        trace_main._first_llm_started_at(
            {
                "usage_by_iteration": [
                    {"started_at": ""},
                    {"started_at": "2026-12-23T19:36:40+00:00"},
                    {"started_at": "2026-12-23T19:36:45+00:00"},
                ]
            }
        )
        == "2026-12-23T19:36:40+00:00"
    )


def _pipeline_trace(
    *,
    trace_id: str,
    ts: str,
    outcome: str,
    user_message: str,
    tools: list[dict],
    iterations: int = 0,
    usage_by_iteration: list[dict] | None = None,
    reply: str = "ok",
) -> dict:
    return {
        "chat_id": "__market_summary__",
        "ts": ts,
        "trace_id": trace_id,
        "user_message": user_message,
        "fast_path": False,
        "playbook_hits": [],
        "history_msg_count": 0,
        "history_char_count": 0,
        "tools": tools,
        "iterations": iterations,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "usage_by_iteration": usage_by_iteration or [],
        "total_ms": 120,
        "outcome": outcome,
        "reply": reply,
        "reply_char_count": len(reply),
        "model": "openai/gpt-oss-120b",
        "ttl": 1234567890,
        "bucket": "trace",
    }


def test_list_market_summary_full_lifecycle_alignment(local_store, capsys):
    backend = get_backend()
    samples = [
        ("ms-sync", "2026-12-24T00:00:00+00:00", "sync_completed", "refresh_news(days_back=1)", 0, []),
        ("ms-hol", "2026-12-24T01:00:00+00:00", "non_trading_day", "push_daily_summary", 0, []),
        (
            "ms-gerr",
            "2026-12-24T02:00:00+00:00",
            "groq_error",
            "market_summary(days_back=1)",
            1,
            [
                {
                    "iteration": 1,
                    "started_at": "2026-12-24T02:00:01+00:00",
                    "duration_ms": 250,
                    "prompt": 0,
                    "completion": 0,
                    "action": "error",
                    "event": "groq_error",
                    "status_code": 503,
                    "error": "service unavailable",
                }
            ],
        ),
        ("ms-pok", "2026-12-24T02:01:00+00:00", "push_completed", "push_daily_summary", 0, []),
        ("ms-pperr", "2026-12-24T02:02:00+00:00", "push_partial_error", "push_daily_summary", 0, []),
    ]
    for tid, ts, outcome, umsg, iters, ubi in samples:
        backend.save_trace(
            _pipeline_trace(
                trace_id=tid,
                ts=ts,
                outcome=outcome,
                user_message=umsg,
                tools=[],
                iterations=iters,
                usage_by_iteration=ubi,
            )
        )

    assert _run(["list", "--chat-id", "__market_summary__"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 6  # header + 5 rows
    # Every row aligns its total_ms column ("120") at the exact same character index
    header = lines[0]
    total_ms_end = header.index("total_ms") + len("total_ms")
    for row in lines[1:]:
        assert row[total_ms_end - 3 : total_ms_end] == "120"
    joined = "\n".join(lines)
    for outcome in ("sync_completed", "non_trading_day", "groq_error", "push_completed", "push_partial_error"):
        assert outcome in joined
    # groq_error row displays its Taipei llm_start (10:00:01) and llm_ms (250)
    groq_row = next(line for line in lines if "ms-gerr" in line)
    assert "2026-12-24 10:00:01" in groq_row
    assert "250" in groq_row


def test_show_renders_sync_completed_groq_error_and_push_partial_error_receipts(local_store, capsys):
    backend = get_backend()
    backend.save_trace(
        _pipeline_trace(
            trace_id="sync-1",
            ts="2026-12-24T00:00:00+00:00",
            outcome="sync_completed",
            user_message="refresh_news(days_back=1)",
            tools=[
                {
                    "iteration": 1,
                    "name": "fetch_company_news",
                    "args": '{"symbols": 12}',
                    "duration_ms": 50,
                    "result_type": "list",
                    "result_size": 10,
                    "ok": True,
                    "summary_preview": "ok=12/12, kept=10/12 (drop: junk=1, irrel=1, nodate=0, stale=0)",
                },
                {
                    "iteration": 1,
                    "name": "fetch_tech_news",
                    "args": '{"date_from": "2026-12-23"}',
                    "duration_ms": 20,
                    "result_type": "list",
                    "result_size": 2,
                    "ok": True,
                    "summary_preview": "kept=2/5 (drop: junk=0, non_ai=3, nodate=0, stale=0)",
                },
                {
                    "iteration": 1,
                    "name": "insert_news",
                    "args": '{"candidates": 12}',
                    "duration_ms": 5,
                    "result_type": "int",
                    "result_size": 12,
                    "ok": True,
                    "date_range": "2026-12-24",
                    "summary_preview": "candidates=12, inserted=12, duplicates=0",
                },
            ],
            reply="同步完成：候選 12 則、新寫入 12 則（日期區間 2026-12-24），失敗標的：無",
        )
    )
    backend.save_trace(
        _pipeline_trace(
            trace_id="gerr-1",
            ts="2026-12-24T02:00:00+00:00",
            outcome="groq_error",
            user_message="market_summary(days_back=1)",
            iterations=1,
            usage_by_iteration=[
                {
                    "iteration": 1,
                    "started_at": "2026-12-24T02:00:01+00:00",
                    "duration_ms": 310,
                    "prompt": 0,
                    "completion": 0,
                    "action": "error",
                    "event": "groq_error",
                    "status_code": 503,
                    "error": "service unavailable",
                }
            ],
            tools=[
                {
                    "iteration": 1,
                    "name": "select_news",
                    "args": '{"days_back": 1}',
                    "duration_ms": 3,
                    "result_type": "dict",
                    "result_size": 5,
                    "ok": True,
                    "date_range": "2026-12-24",
                    "evidence_preview": [],
                },
                {
                    "iteration": 1,
                    "name": "fetch_index_quotes",
                    "args": "{}",
                    "duration_ms": 20,
                    "result_type": "list",
                    "result_size": 4,
                    "ok": True,
                    "summary_preview": "SPY 742.09 (-0.16%)",
                },
                {
                    "iteration": 1,
                    "name": "fetch_stock_quotes",
                    "args": '{"symbols": 12}',
                    "duration_ms": 40,
                    "result_type": "list",
                    "result_size": 12,
                    "ok": True,
                    "summary_preview": "12/12",
                },
            ],
            reply="Groq 呼叫失敗：service unavailable",
        )
    )
    backend.save_trace(
        _pipeline_trace(
            trace_id="pperr-1",
            ts="2026-12-24T02:02:00+00:00",
            outcome="push_partial_error",
            user_message="push_daily_summary",
            tools=[
                {
                    "iteration": 1,
                    "name": "check_trading_day",
                    "args": '{"ny_date": "2026-12-23"}',
                    "duration_ms": 2,
                    "result_type": "bool",
                    "result_size": 1,
                    "ok": True,
                    "summary_preview": "ny_date=2026-12-23, trading_day=True",
                },
                {
                    "iteration": 1,
                    "name": "push_subscribers",
                    "args": '{"summary_date": "2026-12-24", "total": 2}',
                    "duration_ms": 35,
                    "result_type": "dict",
                    "result_size": 1,
                    "ok": False,
                    "date_range": "2026-12-24",
                    "summary_preview": "total=2, sent=1, already_notified=0, failed=1",
                    "error": "403 Forbidden",
                },
            ],
            reply="推播結果（2026-12-24，新聞區間 2026-12-24）：成功 1 / 已通知跳過 0 / 失敗 1（共 2 位活躍訂閱者）",
        )
    )

    assert _run(["show", "sync-1"]) == 0
    sync_out = capsys.readouterr().out
    assert "#1 (no LLM call)" in sync_out
    assert "fetch_company_news" in sync_out
    assert "fetch_tech_news" in sync_out
    assert "insert_news" in sync_out
    assert "date_range: 2026-12-24" in sync_out
    assert "preview: candidates=12, inserted=12, duplicates=0" in sync_out

    assert _run(["show", "gerr-1"]) == 0
    gerr_out = capsys.readouterr().out
    assert "#1 LLM ERROR @ 2026-12-24 10:00:01 (310ms | groq_error status=503) service unavailable" in gerr_out
    assert "select_news" in gerr_out
    assert "fetch_index_quotes" in gerr_out
    assert "fetch_stock_quotes" in gerr_out
    assert "preview: SPY 742.09 (-0.16%)" in gerr_out
    assert "preview: 12/12" in gerr_out

    assert _run(["show", "pperr-1"]) == 0
    pperr_out = capsys.readouterr().out
    assert "#1 (no LLM call)" in pperr_out
    assert "check_trading_day" in pperr_out
    assert "push_subscribers" in pperr_out
    assert "-> FAIL" in pperr_out
    assert "preview: total=2, sent=1, already_notified=0, failed=1" in pperr_out
    assert "error: 403 Forbidden" in pperr_out
