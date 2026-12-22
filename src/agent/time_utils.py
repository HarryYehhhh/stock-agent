"""Shared timezone and timestamp helpers (Asia/Taipei & America/New_York).

Stdlib-only module with no imports from other `agent` packages so it can be
imported anywhere without circular-import risk.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
NY_TZ = ZoneInfo("America/New_York")


def taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def taipei_today() -> date:
    return taipei_now().date()


def ny_today() -> date:
    return datetime.now(NY_TZ).date()


def parse_epoch_seconds(value: Any) -> float | None:
    """Parse a positive finite Unix timestamp (seconds), or return None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts) or ts <= 0:
        return None
    return ts


def format_taipei_iso(epoch_seconds: Any) -> str | None:
    """Convert Unix epoch seconds into an Asia/Taipei (UTC+8) ISO8601 string."""
    ts = parse_epoch_seconds(epoch_seconds)
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=TAIPEI_TZ).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def to_taipei_date(value: Any) -> str | None:
    """Normalize an ISO8601 timestamp, pure YYYY-MM-DD date, or Unix epoch
    into an Asia/Taipei YYYY-MM-DD string. Returns None if invalid/missing."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        iso = format_taipei_iso(value)
        return iso[:10] if iso else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        if len(text) >= 10:
            try:
                return date.fromisoformat(text[:10]).isoformat()
            except ValueError:
                return None
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(TAIPEI_TZ)
    return dt.date().isoformat()


def format_taipei_datetime(value: Any) -> str | None:
    """Format an ISO8601 timestamp or Unix epoch as Asia/Taipei `YYYY-MM-DD HH:MM`.
    Returns None if missing/invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = parse_epoch_seconds(value)
        if ts is None:
            return None
        try:
            return datetime.fromtimestamp(ts, tz=TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")
