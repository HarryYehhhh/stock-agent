"""Pure-Python read-only Data Table Explorer service for Local SQLite and DynamoDB.

Intentionally has zero FastAPI dependency so it can be unit-tested directly
and never pulls web framework dependencies into Lambda handlers.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Callable, Mapping

from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import Binary

from agent.agent import _truncate_error
from agent.config import (
    company_summaries_table,
    conversations_table,
    corrections_table,
    earnings_calendar_table,
    earnings_notifications_table,
    news_table,
    processed_updates_table,
    rate_limits_table,
    subscribers_table,
    traces_table,
    watchlist_table,
)
from agent.db.backend import get_backend, selected_backend_name

DEFAULT_LIMIT = 25
MAX_LIMIT = 50
MAX_CURSOR_LEN = 4096
MAX_FILTER_PAGES = 3
EXACT_COUNT_MAX_PAGES = 20
EXACT_COUNT_MAX_ITEMS = 50_000

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT_RE = re.compile(r"^-?\d+$")


class TableNotFoundError(LookupError):
    """Raised when a requested table is not in the whitelist or unavailable."""


@dataclass(frozen=True)
class GsiSpec:
    name: str
    pk: str
    sk: str | None
    filter_label: str
    options: tuple[str, ...] | None = None
    default: str | None = None
    sqlite_col: str | None = None
    validate_date: bool = False


@dataclass(frozen=True)
class TableSpec:
    name: str
    label: str
    description: str
    sqlite_table: str
    pk: str
    pk_type: str  # "S" or "N"
    sk: str | None
    sk_type: str | None
    ddb_attr: str | None
    ddb_physical_fn: Callable[[], str] | None
    ddb_has_ttl: bool
    sqlite_has_ttl: bool
    ttl_note: str
    ddb_columns: tuple[str, ...]
    sqlite_columns: tuple[str, ...]
    sqlite_order_by: str
    sqlite_search_cols: tuple[str, ...]
    gsi: GsiSpec | None = None
    pk_scan_forward: bool = False
    sqlite_only: bool = False
    sqlite_json_cols: tuple[str, ...] = ()
    sqlite_bool_cols: tuple[str, ...] = ()


_TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec(
        name="company-summaries",
        label="個股財報摘要快取",
        description="個股財報前瞻摘要快取（Groq 產出）",
        sqlite_table="company_summaries",
        pk="symbol",
        pk_type="S",
        sk="earning_date",
        sk_type="S",
        ddb_attr="_company_summaries",
        ddb_physical_fn=company_summaries_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=False,
        ttl_note="30 天（SQLite 無 ttl）",
        ddb_columns=("symbol", "earning_date", "created_at", "summary", "ttl"),
        sqlite_columns=("symbol", "earning_date", "created_at", "summary"),
        sqlite_order_by="created_at DESC, symbol ASC, earning_date DESC",
        sqlite_search_cols=("symbol", "earning_date", "summary", "created_at"),
    ),
    TableSpec(
        name="conversations",
        label="對話紀錄",
        description="各 chat_id 的多輪對話歷史紀錄",
        sqlite_table="conversations",
        pk="chat_id",
        pk_type="S",
        sk="timestamp",
        sk_type="S",
        ddb_attr="_conversations",
        ddb_physical_fn=conversations_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=True,
        ttl_note="30 天",
        ddb_columns=("chat_id", "timestamp", "role", "content", "ttl"),
        sqlite_columns=("chat_id", "timestamp", "role", "content", "ttl"),
        sqlite_order_by="timestamp DESC, id DESC",
        sqlite_search_cols=("chat_id", "role", "content", "timestamp"),
    ),
    TableSpec(
        name="corrections",
        label="使用者糾正審核",
        description="使用者透過 /correct 提交的糾正內容，待維護者審核",
        sqlite_table="corrections",
        pk="correction_id",
        pk_type="S",
        sk=None,
        sk_type=None,
        ddb_attr="_corrections",
        ddb_physical_fn=corrections_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=True,
        ttl_note="90 天",
        ddb_columns=("status", "created_at", "chat_id", "correction_text", "ttl"),
        sqlite_columns=("status", "created_at", "chat_id", "correction_text", "ttl"),
        sqlite_order_by="created_at DESC",
        sqlite_search_cols=(
            "correction_id",
            "chat_id",
            "status",
            "correction_text",
            "context_question",
            "context_answer",
        ),
        gsi=GsiSpec(
            name="status-index",
            pk="status",
            sk="created_at",
            filter_label="Status",
            options=("pending", "reviewed", "applied", "dismissed"),
            default=None,
            sqlite_col="status",
        ),
    ),
    TableSpec(
        name="earnings-calendar",
        label="財報行事曆快取",
        description="追蹤標的之 Finnhub 財報日期、EPS 與營收預估快取",
        sqlite_table="earnings_calendar",
        pk="symbol",
        pk_type="S",
        sk="earning_date",
        sk_type="S",
        ddb_attr="_earnings_calendar",
        ddb_physical_fn=earnings_calendar_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=False,
        ttl_note="45 天（SQLite 無 ttl）",
        ddb_columns=(
            "symbol",
            "earning_date",
            "extended_hour",
            "eps_estimate",
            "revenue_estimate",
            "updated_at",
            "ttl",
        ),
        sqlite_columns=(
            "symbol",
            "earning_date",
            "extended_hour",
            "eps_estimate",
            "revenue_estimate",
            "updated_at",
        ),
        sqlite_order_by="earning_date ASC, symbol ASC",
        sqlite_search_cols=("symbol", "earning_date", "extended_hour"),
        gsi=GsiSpec(
            name="earning-date-index",
            pk="earning_date",
            sk=None,
            filter_label="Earning Date (YYYY-MM-DD)",
            options=None,
            default=None,
            sqlite_col="earning_date",
            validate_date=True,
        ),
    ),
    TableSpec(
        name="earnings-notifications",
        label="推播去重紀錄",
        description="財報提醒與每日摘要推播的去重發送紀錄",
        sqlite_table="earnings_notifications",
        pk="chat_id",
        pk_type="S",
        sk="notify_key",
        sk_type="S",
        ddb_attr="_earnings_notifications",
        ddb_physical_fn=earnings_notifications_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=False,
        ttl_note="30 天（SQLite 無 ttl）",
        ddb_columns=("chat_id", "notify_key", "sent_at", "ttl"),
        sqlite_columns=("chat_id", "symbol", "earning_date", "sent_at"),
        sqlite_order_by="sent_at DESC, chat_id ASC",
        sqlite_search_cols=("chat_id", "symbol", "earning_date", "sent_at"),
    ),
    TableSpec(
        name="news",
        label="新聞與摘要快取",
        description="科技股個股新聞 + AI 產業新聞快取（DynamoDB 另以 bucket=market_summary 存每日摘要快取）",
        sqlite_table="news",
        pk="headline",
        pk_type="S",
        sk=None,
        sk_type=None,
        ddb_attr="_news",
        ddb_physical_fn=news_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=False,
        ttl_note="14 天（摘要快取 2 天；SQLite 無 ttl）",
        ddb_columns=(
            "published_at",
            "bucket",
            "category",
            "symbol",
            "headline",
            "source",
            "ttl",
        ),
        sqlite_columns=("published_at", "category", "symbol", "headline", "source"),
        sqlite_order_by="published_at DESC, id DESC",
        sqlite_search_cols=(
            "headline",
            "summary",
            "symbol",
            "category",
            "source",
            "published_at",
        ),
        gsi=GsiSpec(
            name="published-at-index",
            pk="bucket",
            sk="published_at",
            filter_label="Bucket",
            options=("news", "market_summary", "all"),
            default="news",
            sqlite_col=None,
        ),
        sqlite_bool_cols=("high_credibility",),
    ),
    TableSpec(
        name="processed-updates",
        label="Telegram Update 去重",
        description="已處理之 Telegram update_id 去重紀錄",
        sqlite_table="processed_updates",
        pk="update_id",
        pk_type="N",
        sk=None,
        sk_type=None,
        ddb_attr="_processed_updates",
        ddb_physical_fn=processed_updates_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=True,
        ttl_note="1 小時",
        ddb_columns=("update_id", "ttl"),
        sqlite_columns=("update_id", "ttl"),
        sqlite_order_by="update_id DESC",
        sqlite_search_cols=("update_id",),
    ),
    TableSpec(
        name="rate-limits",
        label="速率限制計數",
        description="每 chat_id 分鐘窗與日窗限流計數與通知狀態",
        sqlite_table="rate_limits",
        pk="chat_id",
        pk_type="S",
        sk="window_key",
        sk_type="S",
        ddb_attr="_rate_limits",
        ddb_physical_fn=rate_limits_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=True,
        ttl_note="2 分鐘 / 26 小時",
        ddb_columns=("chat_id", "window_key", "hit_count", "notified", "ttl"),
        sqlite_columns=("chat_id", "window_key", "hit_count", "notified", "ttl"),
        sqlite_order_by="window_key DESC, chat_id ASC",
        sqlite_search_cols=("chat_id", "window_key"),
        sqlite_bool_cols=("notified",),
    ),
    TableSpec(
        name="subscribers",
        label="訂閱者清單",
        description="推播訂閱者名單與啟用狀態",
        sqlite_table="subscribers",
        pk="chat_id",
        pk_type="S",
        sk=None,
        sk_type=None,
        ddb_attr="_subscribers",
        ddb_physical_fn=subscribers_table,
        ddb_has_ttl=False,
        sqlite_has_ttl=False,
        ttl_note="無 TTL",
        ddb_columns=("chat_id", "active", "subscribed_at"),
        sqlite_columns=("chat_id", "active", "subscribed_at"),
        sqlite_order_by="subscribed_at DESC, chat_id ASC",
        sqlite_search_cols=("chat_id", "subscribed_at"),
        sqlite_bool_cols=("active",),
    ),
    TableSpec(
        name="traces",
        label="對話與任務 Trace",
        description="對話與排程任務的執行追蹤紀錄（工具呼叫、延遲、token 用量）",
        sqlite_table="traces",
        pk="chat_id",
        pk_type="S",
        sk="sk",
        sk_type="S",
        ddb_attr="_traces",
        ddb_physical_fn=traces_table,
        ddb_has_ttl=True,
        sqlite_has_ttl=True,
        ttl_note="30 天",
        ddb_columns=(
            "ts",
            "chat_id",
            "outcome",
            "total_ms",
            "iterations",
            "user_message",
            "ttl",
        ),
        sqlite_columns=(
            "ts",
            "chat_id",
            "outcome",
            "total_ms",
            "iterations",
            "user_message",
            "ttl",
        ),
        sqlite_order_by="ts DESC, id DESC",
        sqlite_search_cols=(
            "trace_id",
            "chat_id",
            "outcome",
            "user_message",
            "model",
            "ts",
        ),
        gsi=GsiSpec(
            name="trace-time-index",
            pk="bucket",
            sk="ts",
            filter_label="Bucket",
            options=("trace",),
            default="trace",
            sqlite_col=None,
        ),
        sqlite_json_cols=("playbook_hits", "tools", "usage", "usage_by_iteration"),
        sqlite_bool_cols=("fast_path",),
    ),
    TableSpec(
        name="watchlist",
        label="使用者追蹤股票",
        description="各訂閱者自訂追蹤之個股清單與排序",
        sqlite_table="watchlist",
        pk="chat_id",
        pk_type="S",
        sk="symbol",
        sk_type="S",
        ddb_attr="_watchlist",
        ddb_physical_fn=watchlist_table,
        ddb_has_ttl=False,
        sqlite_has_ttl=False,
        ttl_note="無 TTL",
        ddb_columns=("chat_id", "symbol", "position"),
        sqlite_columns=("chat_id", "symbol", "position"),
        sqlite_order_by="chat_id ASC, position ASC, symbol ASC",
        sqlite_search_cols=("chat_id", "symbol"),
        pk_scan_forward=True,
    ),
    TableSpec(
        name="market-summaries",
        label="每日摘要快取（Local 專屬）",
        description="Local SQLite 專屬每日市場摘要快取表（DynamoDB 模式存於 news 表 bucket=market_summary）",
        sqlite_table="market_summaries",
        pk="id",
        pk_type="N",
        sk=None,
        sk_type=None,
        ddb_attr=None,
        ddb_physical_fn=None,
        ddb_has_ttl=False,
        sqlite_has_ttl=False,
        ttl_note="無 TTL",
        ddb_columns=(),
        sqlite_columns=("id", "summary_date", "days_back", "created_at", "summary"),
        sqlite_order_by="id DESC",
        sqlite_search_cols=("summary_date", "summary", "created_at"),
        sqlite_only=True,
        sqlite_json_cols=("news_ids",),
    ),
)

TABLE_REGISTRY: Mapping[str, TableSpec] = MappingProxyType(
    {spec.name: spec for spec in _TABLE_SPECS}
)


def _normalize_ddb_value(value: Any) -> Any:
    """Recursively convert DynamoDB types (Decimal, set, bytes) into JSON-safe values."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        if value % 1 == 0:
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {str(k): _normalize_ddb_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_ddb_value(v) for v in value]
    if isinstance(value, (set, frozenset)):
        normalized = [_normalize_ddb_value(v) for v in value]
        return sorted(normalized, key=lambda x: str(x))
    if isinstance(value, Binary):
        return base64.b64encode(bytes(value.value)).decode("ascii")
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return value


def _restore_ddb_key(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert JSON-decoded cursor key back to boto3-safe DynamoDB key dict."""
    restored: dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(v, float):
            restored[k] = Decimal(str(v))
        else:
            restored[k] = v
    return restored


def _normalize_sqlite_row(spec: TableSpec, row: dict[str, Any]) -> dict[str, Any]:
    """Deserialize SQLite JSON-string columns and integer boolean flags."""
    item = dict(row)
    for col in spec.sqlite_json_cols:
        raw = item.get(col)
        if isinstance(raw, str):
            try:
                item[col] = json.loads(raw)
            except (ValueError, TypeError):
                pass
    for col in spec.sqlite_bool_cols:
        if col in item and item[col] is not None:
            item[col] = bool(item[col])
    return item


def _encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str, *, expected_backend: str, expected_table: str) -> dict[str, Any]:
    if len(cursor) > MAX_CURSOR_LEN:
        raise ValueError("Invalid cursor: exceeds maximum length")
    try:
        raw_bytes = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid cursor encoding") from exc

    if not isinstance(data, dict):
        raise ValueError("Invalid cursor payload")
    if data.get("v") != 1:
        raise ValueError("Unsupported cursor version")
    if data.get("b") != expected_backend:
        raise ValueError("Cursor backend mismatch")
    if data.get("t") != expected_table:
        raise ValueError("Cursor table mismatch")

    if expected_backend == "local":
        offset = data.get("offset")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("Invalid cursor offset")
    else:
        lek = data.get("lek")
        if not isinstance(lek, dict) or not lek:
            raise ValueError("Invalid cursor key")

    return data


def _resolve_table(table_name: str, backend_name: str) -> TableSpec:
    spec = TABLE_REGISTRY.get(table_name)
    if spec is None:
        raise TableNotFoundError(f"Unknown table: {table_name!r}")
    if backend_name == "dynamodb" and spec.sqlite_only:
        raise TableNotFoundError(
            f"Table {table_name!r} is only available in local SQLite mode; "
            "in DynamoDB mode, market summaries are stored in the 'news' table "
            "under bucket='market_summary'."
        )
    return spec


def _get_ddb_table(backend: Any, spec: TableSpec) -> Any:
    if spec.ddb_attr is None:
        raise TableNotFoundError(f"Table {spec.name!r} is not available in DynamoDB mode")
    return getattr(backend, spec.ddb_attr)


def _physical_name(spec: TableSpec, backend_name: str) -> str:
    if backend_name == "dynamodb" and spec.ddb_physical_fn is not None:
        return spec.ddb_physical_fn()
    return spec.sqlite_table


def _gsi_metadata(spec: TableSpec) -> dict[str, Any] | None:
    if spec.gsi is None:
        return None
    return {
        "name": spec.gsi.name,
        "pk": spec.gsi.pk,
        "sk": spec.gsi.sk,
        "filter_param": "gsi_key",
        "filter_label": spec.gsi.filter_label,
        "options": list(spec.gsi.options) if spec.gsi.options is not None else None,
        "default": spec.gsi.default,
    }


def _summary_columns(spec: TableSpec, backend_name: str) -> list[str]:
    if backend_name == "dynamodb":
        return list(spec.ddb_columns)
    return list(spec.sqlite_columns)


def _parse_pk(spec: TableSpec, pk: str) -> str | int:
    if spec.pk_type == "N":
        if not _INT_RE.fullmatch(pk):
            raise ValueError(f"Invalid integer pk for {spec.name}: {pk!r}")
        return int(pk)
    return pk


def _validate_gsi_key(spec: TableSpec, gsi_key: str | None) -> str | None:
    if gsi_key is None:
        return None
    cleaned = gsi_key.strip()
    if not cleaned:
        return None
    if spec.gsi is None:
        return None
    if spec.gsi.options is not None and cleaned not in spec.gsi.options:
        raise ValueError(
            f"Invalid gsi_key {cleaned!r} for {spec.name}; "
            f"allowed: {', '.join(spec.gsi.options)}"
        )
    if spec.gsi.validate_date:
        if not _DATE_ONLY_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid date gsi_key for {spec.name}: {cleaned!r}")
        try:
            date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid date gsi_key for {spec.name}: {cleaned!r}") from exc
    return cleaned


def _connect_sqlite_readonly(backend: Any):
    conn = backend._connect()
    conn.execute("PRAGMA query_only = ON")
    return conn


def list_tables() -> dict[str, Any]:
    """Return metadata and item counts for all whitelisted tables on the active backend."""
    backend_name = selected_backend_name()
    backend = get_backend()
    tables_out: list[dict[str, Any]] = []

    if backend_name == "local":
        with _connect_sqlite_readonly(backend) as conn:
            for spec in _TABLE_SPECS:
                item_count: int | None = None
                err_msg: str | None = None
                try:
                    row = conn.execute(
                        f"SELECT COUNT(*) AS cnt FROM {spec.sqlite_table}"
                    ).fetchone()
                    item_count = int(row["cnt"]) if row is not None else 0
                except Exception as exc:
                    err_msg = _truncate_error(str(exc))

                tables_out.append(
                    {
                        "name": spec.name,
                        "label": spec.label,
                        "physical_name": spec.sqlite_table,
                        "description": spec.description,
                        "item_count": item_count,
                        "count_mode": "exact",
                        "size_bytes": None,
                        "has_ttl": spec.sqlite_has_ttl,
                        "ttl_note": spec.ttl_note,
                        "key_schema": {
                            "pk": spec.pk,
                            "pk_type": spec.pk_type,
                            "sk": spec.sk,
                            "sk_type": spec.sk_type,
                        },
                        "gsi": _gsi_metadata(spec),
                        "summary_columns": list(spec.sqlite_columns),
                        "error": err_msg,
                    }
                )
        return {
            "backend": "local",
            "read_only": True,
            "count_mode": "exact",
            "count_note": "SQLite 模式使用 SELECT COUNT(*) 即時精確計數。",
            "tables": tables_out,
        }

    # DynamoDB mode: DescribeTable (0 RCU, approximate count)
    for spec in _TABLE_SPECS:
        if spec.sqlite_only:
            continue
        ddb_table = _get_ddb_table(backend, spec)
        phys_name = _physical_name(spec, "dynamodb")
        item_count = None
        size_bytes: int | None = None
        err_msg = None
        try:
            resp = ddb_table.meta.client.describe_table(TableName=ddb_table.name)
            table_desc = resp.get("Table", {})
            item_count = int(table_desc.get("ItemCount", 0))
            size_bytes = int(table_desc.get("TableSizeBytes", 0))
        except Exception as exc:
            err_msg = _truncate_error(str(exc))

        tables_out.append(
            {
                "name": spec.name,
                "label": spec.label,
                "physical_name": phys_name,
                "description": spec.description,
                "item_count": item_count,
                "count_mode": "approx",
                "size_bytes": size_bytes,
                "has_ttl": spec.ddb_has_ttl,
                "ttl_note": spec.ttl_note,
                "key_schema": {
                    "pk": spec.pk,
                    "pk_type": spec.pk_type,
                    "sk": spec.sk,
                    "sk_type": spec.sk_type,
                },
                "gsi": _gsi_metadata(spec),
                "summary_columns": list(spec.ddb_columns),
                "error": err_msg,
            }
        )

    return {
        "backend": "dynamodb",
        "read_only": True,
        "count_mode": "approx",
        "count_note": "DynamoDB 預設使用 DescribeTable 近似筆數（0 RCU，每 ~6 小時更新）；可於單表點擊「精確計數」即時計算。",
        "tables": tables_out,
    }


def count_table_exact(table_name: str) -> dict[str, Any]:
    """Compute an exact (or safely capped) item count for a single whitelisted table."""
    backend_name = selected_backend_name()
    spec = _resolve_table(table_name, backend_name)
    backend = get_backend()
    phys_name = _physical_name(spec, backend_name)

    if backend_name == "local":
        with _connect_sqlite_readonly(backend) as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM {spec.sqlite_table}"
            ).fetchone()
            total = int(row["cnt"]) if row is not None else 0
        return {
            "table": spec.name,
            "physical_name": phys_name,
            "backend": "local",
            "count": total,
            "count_mode": "exact",
            "capped": False,
            "pages_scanned": 1,
            "limits": {
                "max_pages": EXACT_COUNT_MAX_PAGES,
                "max_items": EXACT_COUNT_MAX_ITEMS,
            },
        }

    ddb_table = _get_ddb_table(backend, spec)
    total = 0
    pages_scanned = 0
    capped = False
    exclusive_start_key: dict[str, Any] | None = None

    while True:
        scan_kwargs: dict[str, Any] = {"Select": "COUNT"}
        if exclusive_start_key is not None:
            scan_kwargs["ExclusiveStartKey"] = exclusive_start_key
        resp = ddb_table.scan(**scan_kwargs)
        pages_scanned += 1
        total += int(resp.get("Count", 0))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        if pages_scanned >= EXACT_COUNT_MAX_PAGES or total >= EXACT_COUNT_MAX_ITEMS:
            capped = True
            break
        exclusive_start_key = lek

    return {
        "table": spec.name,
        "physical_name": phys_name,
        "backend": "dynamodb",
        "count": total,
        "count_mode": "capped" if capped else "exact",
        "capped": capped,
        "pages_scanned": pages_scanned,
        "limits": {
            "max_pages": EXACT_COUNT_MAX_PAGES,
            "max_items": EXACT_COUNT_MAX_ITEMS,
        },
    }


def _matches_keyword(item: dict[str, Any], keyword_lower: str) -> bool:
    serialized = json.dumps(item, ensure_ascii=False).lower()
    return keyword_lower in serialized


def _query_sqlite_rows(
    spec: TableSpec,
    backend: Any,
    *,
    limit: int,
    offset: int,
    clean_pk: str | None,
    clean_gsi_key: str | None,
    clean_q: str | None,
) -> dict[str, Any]:
    phys_name = spec.sqlite_table
    summary_cols = _summary_columns(spec, "local")

    # SQLite news table does not hold market_summary rows (they live in market_summaries).
    if spec.name == "news" and clean_gsi_key == "market_summary":
        return {
            "table": spec.name,
            "physical_name": phys_name,
            "backend": "local",
            "query_strategy": "sqlite_query",
            "limit": limit,
            "count": 0,
            "scanned_count": 0,
            "has_more": False,
            "next_cursor": None,
            "filter_bounded": False,
            "note": "SQLite 模式下每日摘要快取存放於 market-summaries 資料表。",
            "filters": {"pk": clean_pk, "gsi_key": clean_gsi_key, "q": clean_q},
            "summary_columns": summary_cols,
            "items": [],
        }

    where_clauses: list[str] = []
    params: list[Any] = []

    if clean_pk is not None:
        pk_val = _parse_pk(spec, clean_pk)
        where_clauses.append(f"{spec.pk} = ?")
        params.append(pk_val)

    if clean_gsi_key is not None and spec.gsi is not None and spec.gsi.sqlite_col is not None:
        where_clauses.append(f"{spec.gsi.sqlite_col} = ?")
        params.append(clean_gsi_key)

    if clean_q is not None and spec.sqlite_search_cols:
        like_pattern = f"%{clean_q.lower()}%"
        or_parts = [
            f"LOWER(CAST({col} AS TEXT)) LIKE ?" for col in spec.sqlite_search_cols
        ]
        where_clauses.append("(" + " OR ".join(or_parts) + ")")
        params.extend([like_pattern] * len(spec.sqlite_search_cols))

    sql = f"SELECT * FROM {spec.sqlite_table}"
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    sql += f" ORDER BY {spec.sqlite_order_by} LIMIT ? OFFSET ?"
    params.extend([limit + 1, offset])

    with _connect_sqlite_readonly(backend) as conn:
        rows = conn.execute(sql, params).fetchall()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [_normalize_sqlite_row(spec, dict(r)) for r in page_rows]
    next_cursor = (
        _encode_cursor({"v": 1, "b": "local", "t": spec.name, "offset": offset + limit})
        if has_more
        else None
    )

    return {
        "table": spec.name,
        "physical_name": phys_name,
        "backend": "local",
        "query_strategy": "sqlite_query",
        "limit": limit,
        "count": len(items),
        "scanned_count": len(page_rows),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "filter_bounded": False,
        "filters": {"pk": clean_pk, "gsi_key": clean_gsi_key, "q": clean_q},
        "summary_columns": summary_cols,
        "items": items,
    }


def _query_ddb_rows(
    spec: TableSpec,
    backend: Any,
    *,
    limit: int,
    start_key: dict[str, Any] | None,
    clean_pk: str | None,
    clean_gsi_key: str | None,
    clean_q: str | None,
) -> dict[str, Any]:
    ddb_table = _get_ddb_table(backend, spec)
    phys_name = _physical_name(spec, "dynamodb")
    summary_cols = _summary_columns(spec, "dynamodb")
    keyword_lower = clean_q.lower() if clean_q is not None else None

    # Effective GSI key when no pk is provided
    effective_gsi_key = clean_gsi_key
    if clean_pk is None and effective_gsi_key is None and spec.gsi is not None:
        effective_gsi_key = spec.gsi.default

    # Strategy 2: single-key table with pk -> GetItem
    if clean_pk is not None and spec.sk is None:
        pk_val = _parse_pk(spec, clean_pk)
        resp = ddb_table.get_item(Key={spec.pk: pk_val})
        raw_item = resp.get("Item")
        items: list[dict[str, Any]] = []
        scanned = 0
        if raw_item is not None:
            scanned = 1
            norm = _normalize_ddb_value(raw_item)
            if keyword_lower is None or _matches_keyword(norm, keyword_lower):
                items.append(norm)
        return {
            "table": spec.name,
            "physical_name": phys_name,
            "backend": "dynamodb",
            "query_strategy": "get_item",
            "limit": limit,
            "count": len(items),
            "scanned_count": scanned,
            "has_more": False,
            "next_cursor": None,
            "filter_bounded": False,
            "filters": {"pk": clean_pk, "gsi_key": clean_gsi_key, "q": clean_q},
            "summary_columns": summary_cols,
            "items": items,
        }

    # Build base operation & kwargs for Strategy 1 (pk_query), 3 (gsi_query), 4 (bounded_scan)
    if clean_pk is not None and spec.sk is not None:
        pk_val = _parse_pk(spec, clean_pk)
        strategy = "pk_query"
        op = ddb_table.query
        base_kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key(spec.pk).eq(pk_val),
            "ScanIndexForward": spec.pk_scan_forward,
        }
    elif spec.name == "news" and effective_gsi_key == "market_summary":
        # DynamoDBBackend.insert_market_summary omits `published_at`, so those
        # cache items are absent from the sparse `published-at-index` GSI.
        strategy = "bounded_scan"
        op = ddb_table.scan
        base_kwargs = {
            "FilterExpression": Attr("bucket").eq("market_summary"),
        }
    elif (
        spec.gsi is not None
        and effective_gsi_key is not None
        and effective_gsi_key != "all"
    ):
        strategy = "gsi_query"
        op = ddb_table.query
        base_kwargs = {
            "IndexName": spec.gsi.name,
            "KeyConditionExpression": Key(spec.gsi.pk).eq(effective_gsi_key),
        }
        if spec.gsi.sk is not None:
            base_kwargs["ScanIndexForward"] = False
    else:
        strategy = "bounded_scan"
        op = ddb_table.scan
        base_kwargs = {}

    max_pages = MAX_FILTER_PAGES if keyword_lower is not None else 1
    matched: list[dict[str, Any]] = []
    scanned_total = 0
    current_start_key = start_key
    last_lek: dict[str, Any] | None = None

    for _ in range(max_pages):
        remaining = limit - len(matched)
        if remaining <= 0:
            break
        call_kwargs = dict(base_kwargs)
        call_kwargs["Limit"] = remaining
        if current_start_key is not None:
            call_kwargs["ExclusiveStartKey"] = current_start_key
        resp = op(**call_kwargs)
        raw_items = resp.get("Items", [])
        scanned_total += int(resp.get("ScannedCount", len(raw_items)))
        for raw_item in raw_items:
            norm = _normalize_ddb_value(raw_item)
            if keyword_lower is None or _matches_keyword(norm, keyword_lower):
                matched.append(norm)
        last_lek = resp.get("LastEvaluatedKey")
        if not last_lek:
            break
        current_start_key = last_lek

    has_more = bool(last_lek)
    next_cursor = (
        _encode_cursor(
            {
                "v": 1,
                "b": "dynamodb",
                "t": spec.name,
                "lek": _normalize_ddb_value(last_lek),
            }
        )
        if has_more and last_lek
        else None
    )

    return {
        "table": spec.name,
        "physical_name": phys_name,
        "backend": "dynamodb",
        "query_strategy": strategy,
        "limit": limit,
        "count": len(matched),
        "scanned_count": scanned_total,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "filter_bounded": keyword_lower is not None,
        "filters": {
            "pk": clean_pk,
            "gsi_key": effective_gsi_key if clean_pk is None else clean_gsi_key,
            "q": clean_q,
        },
        "summary_columns": summary_cols,
        "items": matched,
    }


def query_table_rows(
    table_name: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    pk: str | None = None,
    gsi_key: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """Run a strictly bounded, whitelisted read-only query against a single table."""
    backend_name = selected_backend_name()
    spec = _resolve_table(table_name, backend_name)

    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= MAX_LIMIT):
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")

    clean_pk = (pk or "").strip() or None
    clean_gsi_key = _validate_gsi_key(spec, gsi_key)
    clean_q = (q or "").strip() or None
    clean_cursor = (cursor or "").strip() or None

    backend = get_backend()

    if backend_name == "local":
        offset = 0
        if clean_cursor is not None:
            decoded = _decode_cursor(
                clean_cursor, expected_backend="local", expected_table=spec.name
            )
            offset = int(decoded["offset"])
        return _query_sqlite_rows(
            spec,
            backend,
            limit=limit,
            offset=offset,
            clean_pk=clean_pk,
            clean_gsi_key=clean_gsi_key,
            clean_q=clean_q,
        )

    start_key: dict[str, Any] | None = None
    if clean_cursor is not None:
        decoded = _decode_cursor(
            clean_cursor, expected_backend="dynamodb", expected_table=spec.name
        )
        start_key = _restore_ddb_key(decoded["lek"])

    return _query_ddb_rows(
        spec,
        backend,
        limit=limit,
        start_key=start_key,
        clean_pk=clean_pk,
        clean_gsi_key=clean_gsi_key,
        clean_q=clean_q,
    )
