"""Unit & API tests for the Data Table Explorer (dashboard-table-explorer).

Covers AC-1 ~ AC-7:
- Pure Python tables_service (zero FastAPI dependency, immutable TABLE_REGISTRY)
- Dual-backend symmetry: SQLite (12 tables, exact count) & moto DynamoDB (11 tables, DescribeTable approx)
- Exact count endpoint + DynamoDB bounded page/item cap protection
- Bounded pagination (limit 1..50, cursor encode/decode/security, multi-page traversal)
- DynamoDB query strategies: pk_query, get_item, gsi_query, bounded_scan, keyword q 3-page bound
- Recursive Decimal/set/bytes normalization & SQLite JSON/bool column restoration
- Security boundaries: table whitelist, SQLi, DASHBOARD_READ_ONLY=1, Path Traversal, 503 secret masking
- Node.js unit test for tables.js TTL (Asia/Taipei UTC+8) formatting & expiry detection
"""

from __future__ import annotations

import ast
import base64
import json
import shutil
import subprocess
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from agent.dashboard import tables_service
from agent.db.backend import get_backend
from agent.local_server import _is_read_only_allowed, app

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "src" / "agent" / "dashboard"
STATIC_DIR = DASHBOARD_DIR / "static"


def _make_cursor(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _seed_common_data() -> None:
    backend = get_backend()
    backend.subscribe("chat-1")
    backend.subscribe("chat-2")
    backend.unsubscribe("chat-2")
    backend.save_message("chat-1", "user", "hello <img src=x onerror=alert(1)>")
    backend.save_message("chat-1", "assistant", "hi there")
    backend.add_to_watchlist("chat-1", "NVDA")
    backend.add_to_watchlist("chat-1", "AAPL")
    backend.claim_update_id(1001)
    backend.increment_rate_limit("chat-1", "2026-12-27", int(time.time()) + 3600)
    backend.mark_rate_limit_notified("chat-1", "2026-12-27")
    backend.upsert_earnings_calendar(
        [
            {
                "symbol": "NVDA",
                "date": "2026-12-27",
                "hour": "amc",
                "epsEstimate": 0.85,
                "revenueEstimate": 35000000000.0,
            },
            {
                "symbol": "AAPL",
                "date": "2026-12-28",
                "hour": "bmo",
                "epsEstimate": 2.1,
                "revenueEstimate": 120000000000.0,
            },
        ]
    )
    backend.mark_notified("chat-1", ["NVDA"], "2026-12-27")
    backend.upsert_company_summary("NVDA", "2026-12-27", "NVDA preview summary")
    backend.insert_news(
        [
            {
                "category": "company",
                "symbol": "NVDA",
                "headline": "NVDA launches next-gen GPU",
                "summary": "Details about GPU",
                "url": "https://example.com/nvda",
                "published_at": "2026-12-27T01:00:00+00:00",
                "source": "Reuters",
                "high_credibility": True,
            },
            {
                "category": "tech",
                "symbol": None,
                "headline": "AI chip demand surges",
                "summary": "Industry summary",
                "url": "https://example.com/ai",
                "published_at": "2026-12-27T02:00:00+00:00",
                "source": "Bloomberg",
                "high_credibility": False,
            },
        ]
    )
    backend.insert_market_summary(
        summary="Daily tech briefing",
        news_ids=[1, 2],
        summary_date="2026-12-27",
        days_back=1,
        news_ids_hash="abc123",
    )
    backend.save_trace(
        {
            "chat_id": "chat-1",
            "ts": "2026-12-27T03:00:00+00:00",
            "trace_id": "tr-001",
            "user_message": "NVDA earnings?",
            "fast_path": True,
            "playbook_hits": ["earnings"],
            "history_msg_count": 2,
            "history_char_count": 40,
            "tools": [{"name": "get_quote", "ok": True, "duration_ms": 15}],
            "iterations": 1,
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
            "usage_by_iteration": [{"iteration": 1, "prompt": 50, "completion": 20}],
            "total_ms": 120,
            "outcome": "completed",
            "reply": "NVDA reports soon",
            "reply_char_count": 17,
            "model": "openai/gpt-oss-120b",
            "ttl": int(time.time()) + 3600,
            "bucket": "trace",
        }
    )
    cid = backend.save_correction(
        chat_id="chat-1",
        correction_text="EPS should be 0.90",
        context_question="NVDA EPS?",
        context_answer="0.85",
    )
    backend.update_correction_status(cid, "reviewed")
    backend.save_correction(
        chat_id="chat-2",
        correction_text="Date is off by 1 day",
        context_question="AAPL date?",
        context_answer="2026-12-28",
    )


# ---------------------------------------------------------------------------
# Architecture & Purity
# ---------------------------------------------------------------------------


def test_tables_service_has_no_fastapi_import_and_immutable_registry():
    tree = ast.parse((DASHBOARD_DIR / "tables_service.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "fastapi" not in imported
    assert "starlette" not in imported

    with pytest.raises(TypeError):
        tables_service.TABLE_REGISTRY["injected"] = None  # type: ignore[index]


# ---------------------------------------------------------------------------
# AC-1: Dual-backend table overview & count strategy
# ---------------------------------------------------------------------------


def test_api_tables_sqlite_lists_12_exact_tables(local_store):
    _seed_common_data()
    client = TestClient(app)

    resp = client.get("/api/tables")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == "local"
    assert body["read_only"] is True
    assert body["count_mode"] == "exact"

    tables = {t["name"]: t for t in body["tables"]}
    assert len(tables) == 12
    assert "market-summaries" in tables
    assert tables["subscribers"]["item_count"] == 2
    assert tables["conversations"]["item_count"] == 2
    assert tables["watchlist"]["item_count"] == 2
    assert tables["processed-updates"]["item_count"] == 1
    assert tables["rate-limits"]["item_count"] == 1
    assert tables["earnings-calendar"]["item_count"] == 2
    assert tables["earnings-notifications"]["item_count"] == 1
    assert tables["company-summaries"]["item_count"] == 1
    assert tables["news"]["item_count"] == 2
    assert tables["market-summaries"]["item_count"] == 1
    assert tables["traces"]["item_count"] == 1
    assert tables["corrections"]["item_count"] == 2

    for t in body["tables"]:
        assert t["count_mode"] == "exact"
        assert t["size_bytes"] is None
        assert t["error"] is None
    # SQLite-specific TTL & column convergence
    assert tables["news"]["has_ttl"] is False
    assert "ttl" not in tables["news"]["summary_columns"]
    assert "symbol" in tables["earnings-notifications"]["summary_columns"]


def test_api_tables_dynamodb_lists_11_approx_tables_and_404_market_summaries(aws):
    _seed_common_data()
    client = TestClient(app)

    resp = client.get("/api/tables")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == "dynamodb"
    assert body["read_only"] is True
    assert body["count_mode"] == "approx"

    tables = {t["name"]: t for t in body["tables"]}
    assert len(tables) == 11
    assert "market-summaries" not in tables
    for t in body["tables"]:
        assert t["count_mode"] == "approx"
        assert isinstance(t["item_count"], int)
        assert isinstance(t["size_bytes"], int)
        assert t["error"] is None
    assert tables["news"]["has_ttl"] is True
    assert "ttl" in tables["news"]["summary_columns"]
    assert "notify_key" in tables["earnings-notifications"]["summary_columns"]

    # Direct access to market-summaries in DynamoDB mode -> 404 with guidance
    r_rows = client.get("/api/tables/market-summaries/rows")
    assert r_rows.status_code == 404
    assert "market_summary" in r_rows.json()["detail"]
    r_cnt = client.get("/api/tables/market-summaries/count")
    assert r_cnt.status_code == 404


def test_api_tables_dynamodb_isolates_single_table_describe_failure(aws, monkeypatch):
    backend = get_backend()
    orig_describe = backend._news.meta.client.describe_table

    def flaky_describe(**kwargs):
        if kwargs.get("TableName") == backend._news.name:
            raise RuntimeError("AccessDenied token=LEAK_SECRET_XYZ")
        return orig_describe(**kwargs)

    monkeypatch.setattr(backend._news.meta.client, "describe_table", flaky_describe)
    client = TestClient(app)
    resp = client.get("/api/tables")
    assert resp.status_code == 200
    tables = {t["name"]: t for t in resp.json()["tables"]}
    assert len(tables) == 11
    assert tables["news"]["item_count"] is None
    assert tables["news"]["error"] is not None
    assert "LEAK_SECRET_XYZ" not in tables["news"]["error"]
    assert "token=***" in tables["news"]["error"]
    assert tables["subscribers"]["error"] is None


# ---------------------------------------------------------------------------
# AC-2: Exact count & bounded cap protection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_fixture", ["local_store", "aws"])
def test_api_table_exact_count_symmetry(request, backend_fixture):
    request.getfixturevalue(backend_fixture)
    _seed_common_data()
    client = TestClient(app)

    resp = client.get("/api/tables/subscribers/count")
    assert resp.status_code == 200
    body = resp.json()
    assert body["table"] == "subscribers"
    assert body["count"] == 2
    assert body["count_mode"] == "exact"
    assert body["capped"] is False
    assert body["pages_scanned"] >= 1

    # News table in DynamoDB includes the 2 news items + 1 market_summary cache row
    news_cnt = client.get("/api/tables/news/count").json()
    expected_news = 2 if backend_fixture == "local_store" else 3
    assert news_cnt["count"] == expected_news
    assert news_cnt["capped"] is False


def test_exact_count_dynamodb_caps_on_max_pages(aws, monkeypatch):
    backend = get_backend()
    calls = {"n": 0}

    def fake_scan(**kwargs):
        calls["n"] += 1
        return {
            "Count": 100,
            "LastEvaluatedKey": {"chat_id": f"k-{calls['n']}"},
        }

    monkeypatch.setattr(backend._subscribers, "scan", fake_scan)
    monkeypatch.setattr(tables_service, "EXACT_COUNT_MAX_PAGES", 3)

    client = TestClient(app)
    resp = client.get("/api/tables/subscribers/count")
    assert resp.status_code == 200
    body = resp.json()
    assert body["capped"] is True
    assert body["count_mode"] == "capped"
    assert body["pages_scanned"] == 3
    assert body["count"] == 300


def test_exact_count_dynamodb_caps_on_max_items(aws, monkeypatch):
    backend = get_backend()
    calls = {"n": 0}

    def fake_scan(**kwargs):
        calls["n"] += 1
        return {
            "Count": 60,
            "LastEvaluatedKey": {"chat_id": f"k-{calls['n']}"},
        }

    monkeypatch.setattr(backend._subscribers, "scan", fake_scan)
    monkeypatch.setattr(tables_service, "EXACT_COUNT_MAX_ITEMS", 100)

    client = TestClient(app)
    resp = client.get("/api/tables/subscribers/count")
    assert resp.status_code == 200
    body = resp.json()
    assert body["capped"] is True
    assert body["count_mode"] == "capped"
    assert body["pages_scanned"] == 2
    assert body["count"] == 120


# ---------------------------------------------------------------------------
# AC-3: Bounded pagination, GSI priority & cursor security
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_fixture", ["local_store", "aws"])
def test_multi_page_cursor_traversal_no_dupes_no_missing(request, backend_fixture):
    request.getfixturevalue(backend_fixture)
    backend = get_backend()
    for i in range(35):
        backend.subscribe(f"user-{i:03d}")

    client = TestClient(app)
    collected: list[str] = []
    cursor: str | None = None
    pages = 0

    while True:
        params = {"limit": 10}
        if cursor:
            params["cursor"] = cursor
        resp = client.get("/api/tables/subscribers/rows", params=params)
        assert resp.status_code == 200
        body = resp.json()
        pages += 1
        collected.extend(item["chat_id"] for item in body["items"])
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        cursor = body["next_cursor"]
        assert cursor is not None
        assert pages <= 10

    assert pages == 4
    assert len(collected) == 35
    assert len(set(collected)) == 35


@pytest.mark.parametrize("backend_fixture", ["local_store", "aws"])
def test_limit_bounds_and_cursor_validation_422(request, backend_fixture):
    request.getfixturevalue(backend_fixture)
    expected_backend = "local" if backend_fixture == "local_store" else "dynamodb"
    other_backend = "dynamodb" if expected_backend == "local" else "local"
    client = TestClient(app)

    # Limit bounds
    assert client.get("/api/tables/subscribers/rows", params={"limit": 0}).status_code == 422
    assert client.get("/api/tables/subscribers/rows", params={"limit": 51}).status_code == 422
    r_default = client.get("/api/tables/subscribers/rows")
    assert r_default.status_code == 200
    assert r_default.json()["limit"] == 25

    # Cursor tampering / malformed cases
    bad_cursors = [
        "not-valid-base64!!!",
        base64.urlsafe_b64encode(b"not-json").decode("ascii"),
        _make_cursor({"v": 2, "b": expected_backend, "t": "subscribers", "offset": 0}),
        _make_cursor({"v": 1, "b": other_backend, "t": "subscribers", "offset": 0, "lek": {"chat_id": "1"}}),
        _make_cursor({"v": 1, "b": expected_backend, "t": "news", "offset": 0, "lek": {"headline": "x"}}),
        _make_cursor({"v": 1, "b": expected_backend, "t": "subscribers", "offset": -5}),
        _make_cursor({"v": 1, "b": expected_backend, "t": "subscribers", "lek": {}}),
        "A" * 4097,
    ]
    for bad in bad_cursors:
        r = client.get("/api/tables/subscribers/rows", params={"cursor": bad})
        assert r.status_code == 422, f"Expected 422 for cursor {bad[:40]!r}, got {r.status_code}"


def test_dynamodb_query_strategies_and_filters(aws):
    _seed_common_data()
    client = TestClient(app)

    # 1. news default -> gsi_query (bucket="news")
    r_news = client.get("/api/tables/news/rows")
    assert r_news.status_code == 200
    b_news = r_news.json()
    assert b_news["query_strategy"] == "gsi_query"
    assert b_news["filters"]["gsi_key"] == "news"
    assert b_news["count"] == 2
    assert b_news["items"][0]["headline"] == "AI chip demand surges"

    # news market_summary -> bounded_scan with bucket filter (sparse GSI omits published_at)
    r_ms = client.get("/api/tables/news/rows", params={"gsi_key": "market_summary"})
    assert r_ms.status_code == 200
    assert r_ms.json()["query_strategy"] == "bounded_scan"
    assert r_ms.json()["count"] == 1
    assert r_ms.json()["items"][0]["bucket"] == "market_summary"

    # news all -> bounded_scan (returns all 3)
    r_all = client.get("/api/tables/news/rows", params={"gsi_key": "all"})
    assert r_all.status_code == 200
    assert r_all.json()["query_strategy"] == "bounded_scan"
    assert r_all.json()["count"] == 3

    # invalid gsi_key -> 422
    assert client.get("/api/tables/news/rows", params={"gsi_key": "bogus"}).status_code == 422

    # 2. traces default -> gsi_query
    r_tr = client.get("/api/tables/traces/rows")
    assert r_tr.status_code == 200
    assert r_tr.json()["query_strategy"] == "gsi_query"
    assert r_tr.json()["count"] == 1

    # 3. corrections with status -> gsi_query; without -> bounded_scan
    r_corr_gsi = client.get("/api/tables/corrections/rows", params={"gsi_key": "pending"})
    assert r_corr_gsi.status_code == 200
    assert r_corr_gsi.json()["query_strategy"] == "gsi_query"
    assert r_corr_gsi.json()["count"] == 1
    assert r_corr_gsi.json()["items"][0]["status"] == "pending"

    r_corr_scan = client.get("/api/tables/corrections/rows")
    assert r_corr_scan.status_code == 200
    assert r_corr_scan.json()["query_strategy"] == "bounded_scan"
    assert r_corr_scan.json()["count"] == 2

    # 4. earnings-calendar with earning_date -> gsi_query; invalid date -> 422
    r_ec = client.get("/api/tables/earnings-calendar/rows", params={"gsi_key": "2026-12-27"})
    assert r_ec.status_code == 200
    assert r_ec.json()["query_strategy"] == "gsi_query"
    assert [i["symbol"] for i in r_ec.json()["items"]] == ["NVDA"]
    assert client.get("/api/tables/earnings-calendar/rows", params={"gsi_key": "2026-99-99"}).status_code == 422

    # 5. composite PK -> pk_query (watchlist ascending)
    r_wl = client.get("/api/tables/watchlist/rows", params={"pk": "chat-1"})
    assert r_wl.status_code == 200
    assert r_wl.json()["query_strategy"] == "pk_query"
    assert [i["symbol"] for i in r_wl.json()["items"]] == ["AAPL", "NVDA"]

    # 6. single PK -> get_item
    r_sub = client.get("/api/tables/subscribers/rows", params={"pk": "chat-1"})
    assert r_sub.status_code == 200
    assert r_sub.json()["query_strategy"] == "get_item"
    assert r_sub.json()["count"] == 1

    # 7. processed-updates integer PK & non-integer 422
    r_pu = client.get("/api/tables/processed-updates/rows", params={"pk": "1001"})
    assert r_pu.status_code == 200
    assert r_pu.json()["query_strategy"] == "get_item"
    assert r_pu.json()["items"][0]["update_id"] == 1001
    assert client.get("/api/tables/processed-updates/rows", params={"pk": "abc"}).status_code == 422


def test_dynamodb_keyword_filter_is_bounded_to_3_pages(aws, monkeypatch):
    backend = get_backend()
    calls = {"n": 0}

    def fake_scan(**kwargs):
        calls["n"] += 1
        return {
            "Items": [{"chat_id": f"no-match-{calls['n']}", "active": True}],
            "ScannedCount": 1,
            "LastEvaluatedKey": {"chat_id": f"no-match-{calls['n']}"},
        }

    monkeypatch.setattr(backend._subscribers, "scan", fake_scan)
    client = TestClient(app)

    resp = client.get("/api/tables/subscribers/rows", params={"q": "needle", "limit": 5})
    assert resp.status_code == 200
    body = resp.json()
    assert calls["n"] == tables_service.MAX_FILTER_PAGES == 3
    assert body["filter_bounded"] is True
    assert body["count"] == 0
    assert body["has_more"] is True
    assert body["next_cursor"] is not None


def test_sqlite_news_market_summary_filter_guidance_and_search(local_store):
    _seed_common_data()
    client = TestClient(app)

    r_ms = client.get("/api/tables/news/rows", params={"gsi_key": "market_summary"})
    assert r_ms.status_code == 200
    body = r_ms.json()
    assert body["count"] == 0
    assert "market-summaries" in body["note"]

    r_q = client.get("/api/tables/news/rows", params={"q": "gpu"})
    assert r_q.status_code == 200
    assert [i["symbol"] for i in r_q.json()["items"]] == ["NVDA"]

    # processed-updates non-integer pk -> 422 in SQLite too
    assert client.get("/api/tables/processed-updates/rows", params={"pk": "xyz"}).status_code == 422


# ---------------------------------------------------------------------------
# AC-4: Decimal recursive serialization & SQLite type restoration
# ---------------------------------------------------------------------------


def test_dynamodb_decimal_set_bytes_recursive_normalization(aws):
    backend = get_backend()
    backend._traces.put_item(
        Item={
            "chat_id": "dec-chat",
            "sk": "2026-12-27T04:00:00+00:00#dec-1",
            "bucket": "trace",
            "ts": "2026-12-27T04:00:00+00:00",
            "trace_id": "dec-1",
            "outcome": "completed",
            "total_ms": Decimal("123"),
            "ratio": Decimal("12.34"),
            "nested": {"count": Decimal("5"), "vals": [Decimal("1"), Decimal("2.5")]},
            "tags": {"beta", "alpha"},
            "raw_bytes": b"hello",
            "ttl": Decimal("1799635200"),
        }
    )

    client = TestClient(app)
    resp = client.get("/api/tables/traces/rows", params={"pk": "dec-chat"})
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["total_ms"] == 123 and type(item["total_ms"]) is int
    assert item["ratio"] == 12.34 and type(item["ratio"]) is float
    assert item["nested"] == {"count": 5, "vals": [1, 2.5]}
    assert item["tags"] == ["alpha", "beta"]
    assert item["raw_bytes"] == base64.b64encode(b"hello").decode("ascii")
    assert item["ttl"] == 1799635200 and type(item["ttl"]) is int


def test_sqlite_json_and_bool_restoration(local_store):
    _seed_common_data()
    client = TestClient(app)

    tr_item = client.get("/api/tables/traces/rows").json()["items"][0]
    assert tr_item["fast_path"] is True
    assert tr_item["playbook_hits"] == ["earnings"]
    assert isinstance(tr_item["tools"], list)
    assert tr_item["usage"]["total_tokens"] == 70

    ms_item = client.get("/api/tables/market-summaries/rows").json()["items"][0]
    assert ms_item["news_ids"] == [1, 2]

    subs = {
        i["chat_id"]: i["active"]
        for i in client.get("/api/tables/subscribers/rows").json()["items"]
    }
    assert subs["chat-1"] is True
    assert subs["chat-2"] is False

    rl_item = client.get("/api/tables/rate-limits/rows").json()["items"][0]
    assert rl_item["notified"] is True


# ---------------------------------------------------------------------------
# AC-5: Security boundaries & DASHBOARD_READ_ONLY=1
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_fixture", ["local_store", "aws"])
def test_non_whitelisted_and_sqli_table_names_return_404(request, backend_fixture):
    request.getfixturevalue(backend_fixture)
    client = TestClient(app)
    for bad_name in [
        "users",
        "sqlite_master",
        "news; DROP TABLE news",
        "news' OR '1'='1",
    ]:
        assert client.get(f"/api/tables/{bad_name}/rows").status_code == 404
        assert client.get(f"/api/tables/{bad_name}/count").status_code == 404


def test_dashboard_read_only_guard_for_tables_routes(local_store, monkeypatch):
    _seed_common_data()
    monkeypatch.setenv("DASHBOARD_READ_ONLY", "1")
    client = TestClient(app)

    # Allowed GET/HEAD routes
    assert client.get("/api/tables").status_code == 200
    assert client.head("/api/tables").status_code in {200, 405}
    assert _is_read_only_allowed("HEAD", "/api/tables") is True
    assert _is_read_only_allowed("GET", "/api/tables/news/rows") is True
    assert client.get("/api/tables/news/rows").status_code == 200
    assert client.get("/api/tables/news/count").status_code == 200
    assert client.get("/workflows/assets/tables.js").status_code == 200

    # Blocked write methods & non-dashboard endpoints -> 403
    for method, path in [
        ("POST", "/api/tables"),
        ("DELETE", "/api/tables/news/rows"),
        ("PUT", "/api/tables/news/count"),
        ("POST", "/webhook"),
        ("GET", "/market-summary"),
    ]:
        resp = client.request(method, path)
        assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"

    # Path traversal blocked -> 403 / 404
    assert _is_read_only_allowed("GET", "/api/tables/../webhook") is False
    assert _is_read_only_allowed("GET", "/api/tables/%2e%2e/webhook") is False
    assert client.get("/api/tables/%2e%2e/webhook").status_code == 403
    assert client.get("/workflows/assets/%2e%2e/tables_service.py").status_code == 403


def test_tables_api_backend_error_returns_503_and_masks_secrets(local_store, monkeypatch):
    monkeypatch.setattr(
        get_backend(),
        "_connect",
        MagicMock(
            side_effect=RuntimeError(
                "db fail token=TOP_SECRET_123 https://api.telegram.org/bot11:TG_SECRET/getMe"
            )
        ),
    )
    client = TestClient(app)

    for path in ["/api/tables", "/api/tables/news/count", "/api/tables/news/rows"]:
        resp = client.get(path)
        assert resp.status_code == 503
        assert "TOP_SECRET_123" not in resp.text
        assert "TG_SECRET" not in resp.text
        assert "token=***" in resp.text


# ---------------------------------------------------------------------------
# AC-6: Node.js unit test for tables.js TTL formatting & expiry detection
# ---------------------------------------------------------------------------


def test_tables_js_ttl_formatting_and_helpers_with_node():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    tables_js = STATIC_DIR / "tables.js"
    script = r"""
const assert = require('assert');
const mod = require(process.argv[1]);

// 2026-12-27T00:00:00Z == 1798329600 -> Asia/Taipei 2026-12-27 08:00:00 (UTC+8)
const baseTs = 1798329600;
const future = mod.formatTtlTaipei(baseTs, baseTs - 60);
assert.strictEqual(future.formatted, '2026-12-27 08:00:00 (UTC+8)');
assert.strictEqual(future.expired, false);
assert.strictEqual(future.raw, baseTs);

// Expired when ttl < now
const expired = mod.formatTtlTaipei(baseTs, baseTs + 1);
assert.strictEqual(expired.formatted, '2026-12-27 08:00:00 (UTC+8)');
assert.strictEqual(expired.expired, true);

// UTC evening crosses midnight into next day in Taipei (UTC+8)
// 2026-12-27T17:30:45Z == 1798392645 -> 2026-12-28 01:30:45 (UTC+8)
const crossDay = mod.formatTtlTaipei(1798392645, 1798392000);
assert.strictEqual(crossDay.formatted, '2026-12-28 01:30:45 (UTC+8)');
assert.strictEqual(crossDay.expired, false);

// Invalid inputs return null
assert.strictEqual(mod.formatTtlTaipei(null), null);
assert.strictEqual(mod.formatTtlTaipei(undefined), null);
assert.strictEqual(mod.formatTtlTaipei(0), null);
assert.strictEqual(mod.formatTtlTaipei(-100), null);
assert.strictEqual(mod.formatTtlTaipei('not-a-number'), null);
assert.strictEqual(mod.formatTtlTaipei(12.34), null);

// Truncation & bytes helpers
assert.strictEqual(mod.truncateCell('short', 10), 'short');
assert.strictEqual(mod.truncateCell('abcdefghijk', 5), 'abcde…');
assert.strictEqual(mod.formatBytes(512), '512 B');
assert.strictEqual(mod.formatBytes(2048), '2.0 KB');
assert.strictEqual(mod.formatBytes(2 * 1024 * 1024), '2.00 MB');
console.log('ALL_OK');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(tables_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "ALL_OK" in proc.stdout
