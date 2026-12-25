"""Unit & API tests for the local read-only Workflow & Trace Dashboard (Part B).

Covers AC-4, AC-5, AC-6, AC-7:
- Pure Python service layer (no FastAPI import)
- GET /api/meta, /api/traces, /api/traces/{trace_id} on Local SQLite and moto DynamoDB
- Asia/Taipei YYYY-MM-DD since boundary normalization (TZ-independent)
- Bounded query limits (MAX_LIMIT=100, MAX_SCAN_FETCH=200), 422/404/503 + secret masking
- DASHBOARD_READ_ONLY=1 middleware (2xx/3xx for whitelist, 403 for write/trigger routes)
- Static asset whitelist & Path Traversal protection
- Zero-CDN & zero-innerHTML static security audit
- Node.js evaluation tests of workflows.js::evaluateTracePath across all 3 tasks
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from agent.dashboard import service
from agent.db.backend import get_backend
from agent.local_server import _is_read_only_allowed, app

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "src" / "agent" / "dashboard"
STATIC_DIR = DASHBOARD_DIR / "static"


def _make_trace(
    *,
    trace_id: str,
    chat_id: str,
    ts: str,
    outcome: str,
    user_message: str = "hello",
    fast_path: bool = False,
    tools: list[dict] | None = None,
    iterations: int = 1,
    usage_by_iteration: list[dict] | None = None,
    reply: str | None = "ok reply",
) -> dict:
    usage_entries = (
        usage_by_iteration
        if usage_by_iteration is not None
        else [
            {
                "iteration": 1,
                "started_at": ts,
                "duration_ms": 250,
                "prompt": 100,
                "completion": 40,
                "action": "final_reply",
            }
        ]
        if iterations > 0
        else []
    )
    prompt = sum(u.get("prompt", 0) for u in usage_entries)
    completion = sum(u.get("completion", 0) for u in usage_entries)
    return {
        "chat_id": chat_id,
        "ts": ts,
        "trace_id": trace_id,
        "user_message": user_message,
        "fast_path": fast_path,
        "playbook_hits": [],
        "history_msg_count": 0,
        "history_char_count": 0,
        "tools": tools or [],
        "iterations": iterations,
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
        "usage_by_iteration": usage_entries,
        "total_ms": 420,
        "outcome": outcome,
        "reply": reply,
        "reply_char_count": len(reply) if reply is not None else 0,
        "model": "openai/gpt-oss-120b",
        "ttl": int(time.time()) + 3600,
        "bucket": "trace",
    }


def _seed_three_tasks() -> None:
    backend = get_backend()
    backend.save_trace(
        _make_trace(
            trace_id="ms-001",
            chat_id="__market_summary__",
            ts="2026-12-25T02:00:05+00:00",
            outcome="completed",
            user_message="market_summary(days_back=1)",
            tools=[
                {
                    "iteration": 1,
                    "name": "select_news",
                    "args": '{"days_back": 1}',
                    "duration_ms": 12,
                    "result_type": "dict",
                    "result_size": 5,
                    "ok": True,
                }
            ],
            iterations=1,
            reply="每日科技股摘要",
        )
    )
    backend.save_trace(
        _make_trace(
            trace_id="ag-001",
            chat_id="999888",
            ts="2026-12-25T03:15:00+00:00",
            outcome="fast_path",
            user_message="AAPL 財報什麼時候？",
            fast_path=True,
            iterations=0,
            reply="*AAPL* 財報日",
        )
    )
    backend.save_trace(
        _make_trace(
            trace_id="er-001",
            chat_id="__earnings_reminder__",
            ts="2026-12-25T02:05:00+00:00",
            outcome="notify_completed",
            user_message="notify_earnings(date=2026-12-25)",
            tools=[
                {
                    "iteration": 1,
                    "name": "query_watchlist_earnings",
                    "args": '{"target_date": "2026-12-25"}',
                    "duration_ms": 8,
                    "result_type": "list",
                    "result_size": 1,
                    "ok": True,
                    "summary_preview": "rows=1, subscribers=1, symbols=1, stale=False",
                }
            ],
            iterations=0,
            reply="財報提醒推播完成",
        )
    )


# ---------------------------------------------------------------------------
# Service architecture & purity
# ---------------------------------------------------------------------------


def test_dashboard_service_has_no_fastapi_import():
    tree = ast.parse((DASHBOARD_DIR / "service.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "fastapi" not in imported
    assert "starlette" not in imported


# ---------------------------------------------------------------------------
# AC-4: Read-only API contract & cross-backend symmetry (local + moto DynamoDB)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_fixture", ["local_store", "aws"])
def test_api_meta_and_traces_symmetry(request, backend_fixture):
    request.getfixturevalue(backend_fixture)
    _seed_three_tasks()
    client = TestClient(app)

    meta_resp = client.get("/api/meta")
    assert meta_resp.status_code == 200
    meta = meta_resp.json()
    expected_backend = "local" if backend_fixture == "local_store" else "dynamodb"
    assert meta["backend"] == expected_backend
    assert meta["read_only"] is True
    assert meta["read_only_enforced"] is False
    assert meta["timezone"] == "Asia/Taipei"
    assert meta["utc_offset"] == "+08:00"
    assert meta["limits"] == {"default_limit": 30, "max_limit": 100, "max_scan_fetch": 200}
    assert [t["id"] for t in meta["tasks"]] == [
        "market_summary",
        "agent",
        "earnings_reminder",
    ]
    if expected_backend == "dynamodb":
        assert "AWS DynamoDB" in meta["storage_label"]
    else:
        assert "Local SQLite" in meta["storage_label"]

    # Query all tasks
    all_resp = client.get("/api/traces")
    assert all_resp.status_code == 200
    all_body = all_resp.json()
    assert all_body["backend"] == expected_backend
    assert all_body["count"] == 3
    assert {t["trace_id"] for t in all_body["traces"]} == {"ms-001", "ag-001", "er-001"}

    # Filter per task
    for task_id, expected_id in [
        ("market_summary", "ms-001"),
        ("agent", "ag-001"),
        ("earnings_reminder", "er-001"),
    ]:
        r = client.get("/api/traces", params={"task": task_id})
        assert r.status_code == 200
        body = r.json()
        assert [t["trace_id"] for t in body["traces"]] == [expected_id]
        assert body["traces"][0]["task"] == task_id

    # Filter by outcome
    r_out = client.get("/api/traces", params={"outcome": "fast_path"})
    assert r_out.status_code == 200
    assert [t["trace_id"] for t in r_out.json()["traces"]] == ["ag-001"]

    # Detail endpoint with chat_id
    det = client.get("/api/traces/ms-001", params={"chat_id": "__market_summary__"})
    assert det.status_code == 200
    detail = det.json()
    assert detail["trace_id"] == "ms-001"
    assert detail["task"] == "market_summary"
    assert detail["ts_taipei"].endswith("+08:00")
    assert detail["legacy_no_reply"] is False
    assert len(detail["timeline"]) == 1
    assert detail["timeline"][0]["iteration"] == 1
    assert detail["timeline"][0]["llm_calls"][0]["started_at_taipei"] == "2026-12-25 10:00:05"
    assert detail["timeline"][0]["tools"][0]["name"] == "select_news"

    # Not found -> 404
    assert client.get("/api/traces/does-not-exist").status_code == 404


def test_api_traces_since_taipei_date_boundary(local_store):
    backend = get_backend()
    # 2026-12-24 23:59:59+08:00 == 2026-12-24T15:59:59+00:00 -> BEFORE 2026-12-25 Taipei
    backend.save_trace(
        _make_trace(
            trace_id="before-midnight",
            chat_id="100",
            ts="2026-12-24T15:59:59+00:00",
            outcome="completed",
        )
    )
    # 2026-12-25 01:30:00+08:00 == 2026-12-24T17:30:00+00:00 -> ON 2026-12-25 Taipei!
    backend.save_trace(
        _make_trace(
            trace_id="after-midnight",
            chat_id="100",
            ts="2026-12-24T17:30:00+00:00",
            outcome="completed",
        )
    )

    client = TestClient(app)
    resp = client.get("/api/traces", params={"since": "2026-12-25"})
    assert resp.status_code == 200
    ids = [t["trace_id"] for t in resp.json()["traces"]]
    assert ids == ["after-midnight"]


def test_api_traces_conflicting_task_chat_id_zero_db_calls(local_store, monkeypatch):
    spy = MagicMock(return_value=[])
    monkeypatch.setattr(get_backend(), "list_traces", spy)
    client = TestClient(app)

    for params in [
        {"task": "market_summary", "chat_id": "12345"},
        {"task": "earnings_reminder", "chat_id": "__market_summary__"},
        {"task": "agent", "chat_id": "__earnings_reminder__"},
    ]:
        r = client.get("/api/traces", params=params)
        assert r.status_code == 200
        assert r.json()["traces"] == []
        assert r.json()["fetched"] == 0

    spy.assert_not_called()


def test_api_traces_bounded_fetch_and_validation(local_store, monkeypatch):
    client = TestClient(app)

    # Validation errors -> 422
    assert client.get("/api/traces", params={"limit": 0}).status_code == 422
    assert client.get("/api/traces", params={"limit": 101}).status_code == 422
    assert client.get("/api/traces", params={"task": "unknown"}).status_code == 422
    assert client.get("/api/traces", params={"since": "not-a-date"}).status_code == 422

    # MAX_SCAN_FETCH cap verified when outcome filter triggers memory filtering
    spy = MagicMock(return_value=[])
    monkeypatch.setattr(get_backend(), "list_traces", spy)
    r = client.get("/api/traces", params={"limit": 100, "outcome": "completed"})
    assert r.status_code == 200
    spy.assert_called_once_with(chat_id=None, since=None, limit=service.MAX_SCAN_FETCH)


def test_api_trace_detail_forwards_chat_id_and_legacy_no_reply(local_store, monkeypatch):
    backend = get_backend()
    backend.save_trace(
        _make_trace(
            trace_id="legacy-1",
            chat_id="555",
            ts="2026-12-25T01:00:00+00:00",
            outcome="completed",
            reply=None,
        )
    )
    orig_get_trace = backend.get_trace
    spy = MagicMock(side_effect=orig_get_trace)
    monkeypatch.setattr(backend, "get_trace", spy)

    client = TestClient(app)
    r = client.get("/api/traces/legacy-1", params={"chat_id": "555"})
    assert r.status_code == 200
    body = r.json()
    assert body["legacy_no_reply"] is True
    assert body["reply"] is None
    spy.assert_called_once_with("legacy-1", chat_id="555")


def test_service_normalize_usage_supports_alternate_keys(local_store):
    backend = get_backend()
    # Trace storing prompt/completion instead of prompt_tokens/completion_tokens
    trace = _make_trace(
        trace_id="alt-usage-1",
        chat_id="777",
        ts="2026-12-25T04:00:00+00:00",
        outcome="completed",
    )
    trace["usage"] = {"prompt": 321, "completion": 89}
    backend.save_trace(trace)

    client = TestClient(app)
    list_body = client.get("/api/traces", params={"chat_id": "777"}).json()
    assert list_body["traces"][0]["usage"] == {
        "prompt_tokens": 321,
        "completion_tokens": 89,
        "total_tokens": 410,
    }
    detail = client.get("/api/traces/alt-usage-1", params={"chat_id": "777"}).json()
    assert detail["usage"] == {
        "prompt_tokens": 321,
        "completion_tokens": 89,
        "total_tokens": 410,
    }
    assert service._normalize_usage({"input_tokens": 50, "output_tokens": 20}) == {
        "prompt_tokens": 50,
        "completion_tokens": 20,
        "total_tokens": 70,
    }


def test_read_only_guard_rejects_parent_traversal_defense_in_depth(
    local_store, monkeypatch
):
    assert _is_read_only_allowed("GET", "/workflows/assets/app.js") is True
    assert _is_read_only_allowed("GET", "/workflows/assets/../service.py") is False
    assert _is_read_only_allowed("GET", "/workflows/assets/%2e%2e/service.py") is False
    assert _is_read_only_allowed("GET", "/api/traces/..%2fmeta") is False

    monkeypatch.setenv("DASHBOARD_READ_ONLY", "1")
    client = TestClient(app)
    assert client.get("/workflows/assets/%2e%2e/service.py").status_code == 403
    assert client.get("/api/traces/..%2fmeta").status_code == 403


def test_api_backend_error_returns_503_and_masks_secrets(local_store, monkeypatch):
    monkeypatch.setattr(
        get_backend(),
        "list_traces",
        MagicMock(
            side_effect=RuntimeError(
                "AWS error token=SECRET_API_KEY https://api.telegram.org/bot99:BOT_SECRET/sendMessage"
            )
        ),
    )
    monkeypatch.setattr(
        get_backend(),
        "get_trace",
        MagicMock(side_effect=RuntimeError("boom token=SECRET_DETAIL_KEY")),
    )
    client = TestClient(app)

    r1 = client.get("/api/traces")
    assert r1.status_code == 503
    assert "SECRET_API_KEY" not in r1.text
    assert "BOT_SECRET" not in r1.text
    assert "token=***" in r1.text

    r2 = client.get("/api/traces/any-id")
    assert r2.status_code == 503
    assert "SECRET_DETAIL_KEY" not in r2.text
    assert "token=***" in r2.text


# ---------------------------------------------------------------------------
# AC-5: DASHBOARD_READ_ONLY=1 guard & static route security
# ---------------------------------------------------------------------------


def test_pages_and_static_assets_whitelist_and_path_traversal(local_store):
    client = TestClient(app)

    r_root = client.get("/", follow_redirects=False)
    assert r_root.status_code == 307
    assert r_root.headers["location"] == "/workflows"

    r_page = client.get("/workflows")
    assert r_page.status_code == 200
    assert "text/html" in r_page.headers["content-type"]
    assert "/workflows/assets/app.js" in r_page.text

    for filename, expected_ct in [
        ("styles.css", "text/css"),
        ("workflows.js", "application/javascript"),
        ("app.js", "application/javascript"),
    ]:
        r_asset = client.get(f"/workflows/assets/{filename}")
        assert r_asset.status_code == 200
        assert expected_ct in r_asset.headers["content-type"]

    # Non-whitelisted & Path Traversal attempts -> 404
    for bad_path in [
        "/workflows/assets/index.html",
        "/workflows/assets/unknown.js",
        "/workflows/assets/../../config.py",
        "/workflows/assets/%2e%2e/service.py",
        "/workflows/assets/sub/app.js",
    ]:
        assert client.get(bad_path).status_code == 404


def test_dashboard_read_only_middleware_blocks_non_observability_routes(
    local_store, monkeypatch
):
    client = TestClient(app)

    # Default (DASHBOARD_READ_ONLY unset): dev routes still accessible
    assert client.get("/watchlist/111").status_code == 200

    # Enable read-only guard
    monkeypatch.setenv("DASHBOARD_READ_ONLY", "1")

    # Whitelisted GET/HEAD routes remain accessible
    assert client.get("/", follow_redirects=False).status_code == 307
    assert client.get("/workflows").status_code == 200
    assert client.get("/workflows/assets/app.js").status_code == 200
    assert client.get("/health").status_code == 200
    meta = client.get("/api/meta")
    assert meta.status_code == 200
    assert meta.json()["read_only_enforced"] is True
    assert client.get("/api/traces").status_code == 200
    assert client.get("/api/traces/missing-id").status_code == 404

    # Write / trigger / external-API endpoints return 403
    for method, path in [
        ("POST", "/webhook"),
        ("GET", "/market-summary"),
        ("GET", "/earnings?date_from=2026-12-25&date_to=2026-12-26"),
        ("GET", "/news"),
        ("GET", "/watchlist/111"),
        ("GET", "/watchlist/111/earnings"),
        ("POST", "/api/traces"),
        ("DELETE", "/api/traces/abc"),
    ]:
        resp = client.request(method, path)
        assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"
        assert "read-only" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# AC-6: Static security audit (zero CDN, zero innerHTML) + workflows.js logic
# ---------------------------------------------------------------------------


def test_static_assets_zero_cdn_and_zero_unsafe_dom_sinks():
    # Any http(s):// URL except the standard W3C SVG XML namespace URI is forbidden.
    external_url_re = re.compile(r"https?://(?!www\.w3\.org/2000/svg\b)", re.IGNORECASE)
    unsafe_sink_re = re.compile(r"\b(innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b")

    for path in sorted(STATIC_DIR.iterdir()):
        content = path.read_text(encoding="utf-8")
        assert not external_url_re.search(content), f"Found external URL in {path.name}"
        non_comment_lines = [
            line
            for line in content.splitlines()
            if not line.lstrip().startswith(("*", "//", "/*"))
        ]
        code_text = "\n".join(non_comment_lines)
        assert not unsafe_sink_re.search(code_text), (
            f"Found forbidden DOM sink in {path.name}"
        )


def test_workflows_js_evaluate_trace_path_with_node():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    workflows_js = STATIC_DIR / "workflows.js"
    script = r"""
const assert = require('assert');
const bp = require(process.argv[1]);

const cases = [
  // 1. market_summary: sync_completed
  {
    name: 'ms sync_completed',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'refresh_news(days_back=1)',
      outcome: 'sync_completed',
      tools: [
        { name: 'fetch_company_news', ok: true },
        { name: 'fetch_tech_news', ok: true },
        { name: 'insert_news', ok: true },
      ],
    },
    expect: {
      ms_fetch_company_news: 'success',
      ms_fetch_tech_news: 'success',
      ms_insert_news: 'success',
      ms_check_trading_day: 'skipped',
      ms_select_news_cache: 'skipped',
      ms_fetch_quotes: 'skipped',
      ms_groq_synthesize: 'skipped',
      ms_push_subscribers: 'skipped',
    },
  },
  // 2. market_summary: sync_empty
  {
    name: 'ms sync_empty',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'refresh_news(days_back=1)',
      outcome: 'sync_empty',
      tools: [
        { name: 'fetch_company_news', ok: true },
        { name: 'fetch_tech_news', ok: true },
        { name: 'insert_news', ok: true },
      ],
    },
    expect: { ms_insert_news: 'early_stop', ms_fetch_company_news: 'success' },
  },
  // 3. market_summary: sync_partial_error
  {
    name: 'ms sync_partial_error',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'refresh_news(days_back=1)',
      outcome: 'sync_partial_error',
      tools: [
        { name: 'fetch_company_news', ok: false },
        { name: 'fetch_tech_news', ok: true },
        { name: 'insert_news', ok: true },
      ],
    },
    expect: { ms_fetch_company_news: 'error', ms_fetch_tech_news: 'success', ms_insert_news: 'success' },
  },
  // 4. market_summary: cache_hit
  {
    name: 'ms cache_hit',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'market_summary(days_back=1)',
      outcome: 'cache_hit',
      tools: [{ name: 'select_news', ok: true }],
    },
    expect: {
      ms_select_news_cache: 'early_stop',
      ms_fetch_quotes: 'skipped',
      ms_groq_synthesize: 'skipped',
    },
  },
  // 5. market_summary: completed
  {
    name: 'ms completed',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'market_summary(days_back=1)',
      outcome: 'completed',
      tools: [
        { name: 'select_news', ok: true },
        { name: 'fetch_index_quotes', ok: true },
        { name: 'fetch_stock_quotes', ok: true },
      ],
    },
    expect: {
      ms_select_news_cache: 'success',
      ms_fetch_quotes: 'success',
      ms_groq_synthesize: 'success',
      ms_push_subscribers: 'skipped',
    },
  },
  // 6. market_summary: groq_error with partial quote failure
  {
    name: 'ms groq_error',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'market_summary(days_back=1)',
      outcome: 'groq_error',
      tools: [
        { name: 'select_news', ok: true },
        { name: 'fetch_index_quotes', ok: false },
        { name: 'fetch_stock_quotes', ok: true },
      ],
    },
    expect: {
      ms_select_news_cache: 'success',
      ms_fetch_quotes: 'error',
      ms_groq_synthesize: 'error',
    },
  },
  // 7. market_summary: non_trading_day
  {
    name: 'ms non_trading_day',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'push_daily_summary',
      outcome: 'non_trading_day',
      tools: [{ name: 'check_trading_day', ok: true }],
    },
    expect: {
      ms_check_trading_day: 'early_stop',
      ms_push_subscribers: 'skipped',
    },
  },
  // 8. market_summary: push_partial_error
  {
    name: 'ms push_partial_error',
    task: 'market_summary',
    trace: {
      chat_id: '__market_summary__',
      user_message: 'push_daily_summary',
      outcome: 'push_partial_error',
      tools: [
        { name: 'check_trading_day', ok: true },
        { name: 'push_subscribers', ok: false },
      ],
    },
    expect: {
      ms_check_trading_day: 'success',
      ms_push_subscribers: 'error',
    },
  },
  // 9. agent: fast_path
  {
    name: 'agent fast_path',
    task: 'agent',
    trace: {
      chat_id: '12345',
      outcome: 'fast_path',
      fast_path: true,
      iterations: 0,
      tools: [],
    },
    expect: {
      ag_webhook_sqs: 'success',
      ag_processor_routing: 'success',
      ag_watchlist_fast_path: 'early_stop',
      ag_playbook_offtopic: 'skipped',
      ag_groq_loop: 'skipped',
      ag_tool_exec: 'skipped',
      ag_finalize_reply: 'early_stop',
    },
  },
  // 10. agent: off_topic
  {
    name: 'agent off_topic',
    task: 'agent',
    trace: {
      chat_id: '12345',
      outcome: 'off_topic',
      fast_path: false,
      iterations: 0,
      tools: [],
    },
    expect: {
      ag_watchlist_fast_path: 'success',
      ag_playbook_offtopic: 'early_stop',
      ag_groq_loop: 'skipped',
      ag_tool_exec: 'skipped',
      ag_finalize_reply: 'early_stop',
    },
  },
  // 11. agent: completed with tool + internal __none__
  {
    name: 'agent internal completed',
    task: 'agent',
    trace: {
      chat_id: '__none__',
      outcome: 'completed',
      fast_path: false,
      iterations: 2,
      tools: [{ name: 'get_quote', ok: true }],
    },
    expect: {
      ag_webhook_sqs: 'skipped',
      ag_processor_routing: 'skipped',
      ag_watchlist_fast_path: 'success',
      ag_playbook_offtopic: 'success',
      ag_groq_loop: 'success',
      ag_tool_exec: 'success',
      ag_finalize_reply: 'success',
    },
  },
  // 12. agent: tool_error
  {
    name: 'agent tool_error',
    task: 'agent',
    trace: {
      chat_id: '12345',
      outcome: 'tool_error',
      iterations: 1,
      tools: [{ name: 'get_earnings_calendar', ok: false }],
    },
    expect: {
      ag_groq_loop: 'success',
      ag_tool_exec: 'error',
      ag_finalize_reply: 'error',
    },
  },
  // 13. earnings_reminder: sync_empty
  {
    name: 'er sync_empty',
    task: 'earnings_reminder',
    trace: {
      chat_id: '__earnings_reminder__',
      user_message: 'sync_earnings(days=30)',
      outcome: 'sync_empty',
      tools: [{ name: 'load_watchlist_symbols', ok: true }],
    },
    expect: {
      er_load_symbols: 'early_stop',
      er_fetch_calendar: 'skipped',
      er_cleanup_stale: 'skipped',
      er_query_earnings: 'skipped',
    },
  },
  // 14. earnings_reminder: notify_already_notified
  {
    name: 'er notify_already_notified',
    task: 'earnings_reminder',
    trace: {
      chat_id: '__earnings_reminder__',
      user_message: 'notify_earnings(date=2026-12-25)',
      outcome: 'notify_already_notified',
      tools: [
        { name: 'query_watchlist_earnings', ok: true },
        { name: 'check_unnotified', ok: true },
      ],
    },
    expect: {
      er_load_symbols: 'skipped',
      er_query_earnings: 'success',
      er_dedup_subscribers: 'early_stop',
      er_fetch_company_news: 'skipped',
      er_company_summary: 'skipped',
      er_push_notify: 'skipped',
    },
  },
  // 15. earnings_reminder: notify_completed all cache hit
  {
    name: 'er notify_completed cache_hit',
    task: 'earnings_reminder',
    trace: {
      chat_id: '__earnings_reminder__',
      user_message: 'notify_earnings(date=2026-12-25)',
      outcome: 'notify_completed',
      tools: [
        { name: 'query_watchlist_earnings', ok: true },
        { name: 'check_unnotified', ok: true },
        { name: 'generate_company_summaries', ok: true, summary_preview: 'cache_hit=2, generated=0, fallback=0' },
        { name: 'push_earnings_notifications', ok: true },
      ],
    },
    expect: {
      er_query_earnings: 'success',
      er_dedup_subscribers: 'success',
      er_fetch_company_news: 'skipped',
      er_company_summary: 'early_stop',
      er_push_notify: 'success',
    },
  },
  // 16. earnings_reminder: notify_partial_error
  {
    name: 'er notify_partial_error',
    task: 'earnings_reminder',
    trace: {
      chat_id: '__earnings_reminder__',
      user_message: 'notify_earnings(date=2026-12-25)',
      outcome: 'notify_partial_error',
      tools: [
        { name: 'query_watchlist_earnings', ok: true },
        { name: 'check_unnotified', ok: true },
        { name: 'fetch_company_news', ok: false },
        { name: 'generate_company_summaries', ok: false, summary_preview: 'cache_hit=0, generated=0, fallback=1' },
        { name: 'push_earnings_notifications', ok: false },
      ],
    },
    expect: {
      er_fetch_company_news: 'error',
      er_company_summary: 'error',
      er_push_notify: 'error',
    },
  },
  // 17. earnings_reminder: sync_partial_error when ALL fetches fail -> cleanup skipped (S1)
  {
    name: 'er sync all failed -> cleanup skipped',
    task: 'earnings_reminder',
    trace: {
      chat_id: '__earnings_reminder__',
      user_message: 'sync_earnings(days=30)',
      outcome: 'sync_partial_error',
      tools: [
        { name: 'load_watchlist_symbols', ok: true, result_size: 2 },
        { name: 'fetch_earnings_calendar', ok: false, result_size: 0 },
        {
          name: 'cleanup_stale_earnings',
          ok: true,
          args: '{"attempted": 0, "date_from": "2026-12-25"}',
          result_size: 0,
          summary_preview: 'cleaned=0/0',
        },
      ],
    },
    expect: {
      er_load_symbols: 'success',
      er_fetch_calendar: 'error',
      er_cleanup_stale: 'skipped',
    },
  },
];

for (const c of cases) {
  const actual = bp.evaluateTracePath(c.task, c.trace);
  for (const [nodeId, expectedState] of Object.entries(c.expect)) {
    assert.strictEqual(
      actual[nodeId],
      expectedState,
      `[${c.name}] node ${nodeId}: expected ${expectedState}, got ${actual[nodeId]}`
    );
  }
}

// Pure formatter unit assertions (args object serialization, playbook_hits, usage, shellQuote)
assert.strictEqual(bp.formatToolArgs({ symbol: 'AAPL', days_back: 7 }), '{"symbol":"AAPL","days_back":7}');
assert.strictEqual(bp.formatToolArgs('{"symbol":"NVDA"}'), '{"symbol":"NVDA"}');
assert.strictEqual(bp.formatToolArgs(null), '');
const longArgs = bp.formatToolArgs({ payload: 'x'.repeat(300) }, 50);
assert.strictEqual(longArgs.length, 50);
assert.ok(longArgs.endsWith('...'));

assert.strictEqual(bp.formatPlaybookHit('earnings-query.md'), 'earnings-query.md');
assert.strictEqual(bp.formatPlaybookHit({ source: 'earnings.md#查詢', score: 9.123 }), 'earnings.md#查詢 (9.12)');
assert.strictEqual(bp.formatPlaybookHit({ file: 'quote.md', score: 5 }), 'quote.md (5.00)');
assert.strictEqual(bp.formatPlaybookHit({ path: 'news.md' }), 'news.md');
assert.strictEqual(bp.formatPlaybookHit({ name: 'kb.md', score: 'high' }), 'kb.md (high)');

assert.deepStrictEqual(bp.normalizeUsage({ prompt: 120, completion: 30 }), {
  prompt_tokens: 120,
  completion_tokens: 30,
  total_tokens: 150,
});
assert.deepStrictEqual(
  bp.normalizeUsage({ prompt_tokens: 200, completion_tokens: 40, total_tokens: 240 }),
  { prompt_tokens: 200, completion_tokens: 40, total_tokens: 240 }
);
assert.strictEqual(bp.shellQuote("abc'$(whoami)"), "'abc'\\''$(whoami)'");
assert.strictEqual(bp.formatCompactTaipeiTs('2026-12-25 10:00:05'), '12-25 10:00:05');

console.log(`PASS ${cases.length} workflow trace-path + formatter assertions`);
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(workflows_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "PASS 17 workflow trace-path + formatter assertions" in proc.stdout
