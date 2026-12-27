"""FastAPI router for the local read-only Workflow & Trace Dashboard.

Mounted exclusively by `agent.local_server` — never imported by Lambda handlers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from agent.agent import _truncate_error
from agent.dashboard.service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    get_meta,
    get_trace_detail,
    query_traces,
)
from agent.dashboard.tables_service import (
    DEFAULT_LIMIT as TABLE_DEFAULT_LIMIT,
    MAX_LIMIT as TABLE_MAX_LIMIT,
    TableNotFoundError,
    count_table_exact,
    list_tables,
    query_table_rows,
)

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent / "static"

ALLOWED_ASSETS: dict[str, str] = {
    "styles.css": "text/css; charset=utf-8",
    "workflows.js": "application/javascript; charset=utf-8",
    "tables.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}


@router.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/workflows", status_code=307)


@router.get("/workflows", include_in_schema=False)
async def workflows_page() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(
        content=html,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/workflows/assets/{filename:path}", include_in_schema=False)
async def workflow_asset(filename: str) -> Response:
    media_type = ALLOWED_ASSETS.get(filename)
    if media_type is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    content = (STATIC_DIR / filename).read_text(encoding="utf-8")
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/meta")
async def api_meta() -> dict:
    try:
        return get_meta()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc


@router.get("/api/traces")
async def api_traces(
    task: Literal["all", "agent", "market_summary", "earnings_reminder"] = "all",
    chat_id: str | None = None,
    outcome: str | None = None,
    since: str | None = None,
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> dict:
    try:
        return query_traces(
            task=task,
            chat_id=chat_id,
            outcome=outcome,
            since=since,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc


@router.get("/api/traces/{trace_id}")
async def api_trace_detail(trace_id: str, chat_id: str | None = None) -> dict:
    try:
        detail = get_trace_detail(trace_id, chat_id=chat_id)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return detail


@router.get("/api/tables")
async def api_tables() -> dict:
    try:
        return list_tables()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc


@router.get("/api/tables/{table_name}/count")
async def api_table_count(table_name: str) -> dict:
    try:
        return count_table_exact(table_name)
    except TableNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc


@router.get("/api/tables/{table_name}/rows")
async def api_table_rows(
    table_name: str,
    limit: int = Query(TABLE_DEFAULT_LIMIT, ge=1, le=TABLE_MAX_LIMIT),
    cursor: str | None = None,
    pk: str | None = None,
    gsi_key: str | None = None,
    q: str | None = None,
) -> dict:
    try:
        return query_table_rows(
            table_name,
            limit=limit,
            cursor=cursor,
            pk=pk,
            gsi_key=gsi_key,
            q=q,
        )
    except TableNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Storage backend unavailable: {_truncate_error(str(exc))}",
        ) from exc
