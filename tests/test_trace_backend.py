"""StorageBackend trace persistence (ADR-0013): save_trace / list_traces
round-trip parity between LocalSQLiteBackend and DynamoDBBackend.
"""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock

from agent.db.backend import MAX_GET_TRACE_PAGES, get_backend
from tests.conftest import TRACES, clear_db_caches


def _sample_trace(
    chat_id: str,
    ts: str,
    trace_id: str,
    outcome: str = "completed",
    reply: str | None = "AAPL 財報預計於 8/1 盤後公布。",
) -> dict:
    trace = {
        "chat_id": chat_id,
        "ts": ts,
        "trace_id": trace_id,
        "user_message": "AAPL 財報什麼時候",
        "fast_path": False,
        "playbook_hits": [{"source": "earnings#財報行事曆時間查詢", "score": 10.3}],
        "history_msg_count": 2,
        "history_char_count": 40,
        "tools": [
            {
                "iteration": 1,
                "name": "get_earnings_calendar",
                "args": '{"symbol": "AAPL"}',
                "duration_ms": 120,
                "result_type": "dict",
                "result_size": 3,
                "ok": True,
            }
        ],
        "iterations": 2,
        "usage": {"prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580},
        "usage_by_iteration": [
            {"prompt": 300, "completion": 0},
            {"prompt": 200, "completion": 80},
        ],
        "total_ms": 850,
        "outcome": outcome,
        "reply_char_count": 42,
        "model": "openai/gpt-oss-120b",
        "ttl": 1234567890,
        "bucket": "trace",
    }
    if reply is not None:
        trace["reply"] = reply
    return trace


def _assert_round_trip(backend) -> None:
    trace = _sample_trace("111", "2026-07-29T00:00:00+00:00", "trace-a")
    backend.save_trace(trace)

    results = backend.list_traces(chat_id="111")
    assert len(results) == 1
    got = results[0]
    assert got["chat_id"] == "111"
    assert got["trace_id"] == "trace-a"
    assert got["outcome"] == "completed"
    assert got["fast_path"] is False
    assert got["playbook_hits"] == [{"source": "earnings#財報行事曆時間查詢", "score": 10.3}]
    assert got["history_msg_count"] == 2
    assert got["history_char_count"] == 40
    assert got["tools"] == trace["tools"]
    assert got["iterations"] == 2
    assert got["usage"] == {"prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580}
    assert got["usage_by_iteration"] == trace["usage_by_iteration"]
    assert got["total_ms"] == 850
    assert got["reply"] == "AAPL 財報預計於 8/1 盤後公布。"
    assert got["reply_char_count"] == 42
    assert got["model"] == "openai/gpt-oss-120b"


def test_local_save_and_list_traces_round_trip(local_store):
    _assert_round_trip(get_backend())


def test_dynamodb_save_and_list_traces_round_trip(aws):
    _assert_round_trip(get_backend())


def _assert_filters(backend) -> None:
    backend.save_trace(_sample_trace("111", "2026-07-27T00:00:00+00:00", "t1"))
    backend.save_trace(_sample_trace("111", "2026-07-28T00:00:00+00:00", "t2"))
    backend.save_trace(_sample_trace("222", "2026-07-29T00:00:00+00:00", "t3"))

    # chat_id filter
    by_chat = backend.list_traces(chat_id="111")
    assert {t["trace_id"] for t in by_chat} == {"t1", "t2"}
    # newest first
    assert [t["trace_id"] for t in by_chat] == ["t2", "t1"]

    # since filter (global, no chat_id -> GSI on DynamoDB)
    since_results = backend.list_traces(since="2026-07-28T00:00:00+00:00")
    assert {t["trace_id"] for t in since_results} == {"t2", "t3"}

    # limit
    limited = backend.list_traces(limit=1)
    assert len(limited) == 1

    # no chat_id, no since -> all traces via global index/table
    all_results = backend.list_traces()
    assert {t["trace_id"] for t in all_results} == {"t1", "t2", "t3"}


def test_local_list_traces_filters(local_store):
    _assert_filters(get_backend())


def test_dynamodb_list_traces_filters(aws):
    _assert_filters(get_backend())


def _assert_get_trace(backend) -> None:
    backend.save_trace(_sample_trace("111", "2026-07-27T00:00:00+00:00", "tid-1", reply="reply 1"))
    backend.save_trace(_sample_trace("222", "2026-07-28T00:00:00+00:00", "tid-2", reply="reply 2"))

    # Global lookup without chat_id
    got = backend.get_trace("tid-2")
    assert got is not None
    assert got["trace_id"] == "tid-2"
    assert got["chat_id"] == "222"
    assert got["reply"] == "reply 2"

    # Scoped lookup with matching chat_id
    got_scoped = backend.get_trace("tid-1", chat_id="111")
    assert got_scoped is not None
    assert got_scoped["trace_id"] == "tid-1"
    assert got_scoped["reply"] == "reply 1"

    # Scoped lookup with wrong chat_id misses
    assert backend.get_trace("tid-1", chat_id="222") is None

    # Nonexistent trace_id misses
    assert backend.get_trace("nonexistent") is None
    assert backend.get_trace("nonexistent", chat_id="111") is None


def test_local_get_trace_hit_and_miss(local_store):
    _assert_get_trace(get_backend())


def test_dynamodb_get_trace_hit_and_miss(aws):
    _assert_get_trace(get_backend())


def test_dynamodb_get_trace_paginates_up_to_cap(aws, monkeypatch):
    backend = get_backend()
    # Page 1 returns empty (filtered out) with LastEvaluatedKey; page 2 returns target item.
    target_item = {
        "chat_id": "111",
        "sk": "2026-07-29T00:00:00+00:00#target-id",
        "ts": "2026-07-29T00:00:00+00:00",
        "trace_id": "target-id",
        "user_message": "hi",
        "fast_path": False,
        "playbook_hits": "[]",
        "history_msg_count": 0,
        "history_char_count": 0,
        "tools": "[]",
        "iterations": 1,
        "usage": json.dumps({"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}),
        "usage_by_iteration": "[]",
        "total_ms": 10,
        "outcome": "completed",
        "reply": "found on page 2",
        "reply_char_count": 15,
        "model": "openai/gpt-oss-120b",
        "ttl": 1234567890,
        "bucket": "trace",
    }
    mock_query = MagicMock(
        side_effect=[
            {"Items": [], "LastEvaluatedKey": {"bucket": "trace", "ts": "page1"}},
            {"Items": [target_item]},
        ]
    )
    monkeypatch.setattr(backend._traces, "query", mock_query)

    found = backend.get_trace("target-id")
    assert found is not None
    assert found["reply"] == "found on page 2"
    assert mock_query.call_count == 2
    assert "ExclusiveStartKey" not in mock_query.call_args_list[0].kwargs
    assert mock_query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
        "bucket": "trace",
        "ts": "page1",
    }

    # Verify pagination stops at MAX_GET_TRACE_PAGES when never found
    endless_query = MagicMock(
        return_value={"Items": [], "LastEvaluatedKey": {"bucket": "trace", "ts": "more"}}
    )
    monkeypatch.setattr(backend._traces, "query", endless_query)
    assert backend.get_trace("missing-id") is None
    assert endless_query.call_count == MAX_GET_TRACE_PAGES


def test_local_sqlite_migrates_legacy_traces_table_missing_reply(monkeypatch, tmp_path):
    store_path = tmp_path / "legacy_traces.sqlite3"
    with sqlite3.connect(store_path) as conn:
        conn.execute(
            """
            CREATE TABLE traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                user_message TEXT NOT NULL,
                fast_path INTEGER NOT NULL,
                playbook_hits TEXT NOT NULL,
                history_msg_count INTEGER NOT NULL,
                history_char_count INTEGER NOT NULL,
                tools TEXT NOT NULL,
                iterations INTEGER NOT NULL,
                usage TEXT NOT NULL,
                usage_by_iteration TEXT NOT NULL,
                total_ms INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                reply_char_count INTEGER NOT NULL,
                model TEXT,
                ttl INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO traces (
                chat_id, ts, trace_id, user_message, fast_path, playbook_hits,
                history_msg_count, history_char_count, tools, iterations,
                usage, usage_by_iteration, total_ms, outcome, reply_char_count,
                model, ttl
            ) VALUES (
                '111', '2026-07-01T00:00:00+00:00', 'legacy-1', 'old query', 0, '[]',
                0, 0, '[]', 1, '{}', '[]', 100, 'completed', 55,
                'openai/gpt-oss-120b', 1234567890
            )
            """
        )

    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORE_PATH", str(store_path))
    clear_db_caches()

    backend = get_backend()
    with sqlite3.connect(store_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(traces)")}
    assert "reply" in cols

    legacy = backend.get_trace("legacy-1")
    assert legacy is not None
    assert legacy["reply"] is None
    assert legacy["reply_char_count"] == 55

    # New traces save reply cleanly after migration
    backend.save_trace(_sample_trace("111", "2026-07-29T00:00:00+00:00", "new-1", reply="新回覆"))
    new_trace = backend.get_trace("new-1")
    assert new_trace is not None
    assert new_trace["reply"] == "新回覆"

    clear_db_caches()


def test_dynamodb_reads_legacy_trace_item_without_reply(aws):
    table = aws["ddb"].Table(TRACES)
    table.put_item(
        Item={
            "chat_id": "111",
            "sk": "2026-07-01T00:00:00+00:00#legacy-ddb",
            "ts": "2026-07-01T00:00:00+00:00",
            "trace_id": "legacy-ddb",
            "user_message": "old question",
            "fast_path": False,
            "playbook_hits": "[]",
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": json.dumps([{"iteration": 1, "name": "get_quote", "args": "{}", "duration_ms": 50, "ok": True}]),
            "iterations": 1,
            "usage": json.dumps({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
            "usage_by_iteration": json.dumps([{"prompt": 10, "completion": 5}]),
            "total_ms": 200,
            "outcome": "completed",
            "reply_char_count": 88,
            "model": "openai/gpt-oss-120b",
            "ttl": 1234567890,
            "bucket": "trace",
        }
    )

    backend = get_backend()
    got = backend.get_trace("legacy-ddb")
    assert got is not None
    assert got["reply"] is None
    assert got["reply_char_count"] == 88
    assert got["tools"][0]["name"] == "get_quote"
