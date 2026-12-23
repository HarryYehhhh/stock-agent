"""CLI entry point: python -m agent.trace {list,show} [options].

Turns "查一次請求發生了什麼" from manual CloudWatch log correlation into a
table query and single-trace "Harbor Receipt" timeline against the `traces`
table (see agent.agent.run_agent() & agent.market_summary.generate_market_summary(),
ADR-0013).

Usage:
    PYTHONPATH=src uv run python -m agent.trace list
    PYTHONPATH=src uv run python -m agent.trace list --chat-id 123 --since 2026-07-29
    PYTHONPATH=src uv run python -m agent.trace list --json
    PYTHONPATH=src uv run python -m agent.trace show <trace_id>
    PYTHONPATH=src uv run python -m agent.trace show --latest [--chat-id 123] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from agent.db.backend import get_backend
from agent.time_utils import TAIPEI_TZ, format_taipei_datetime

_LIST_MESSAGE_PREVIEW_CHARS = 24


def _truncate_preview(text: str | None, max_chars: int = _LIST_MESSAGE_PREVIEW_CHARS) -> str:
    single_line = " ".join(str(text or "").splitlines())
    if len(single_line) <= max_chars:
        return single_line
    return single_line[: max_chars - 3] + "..."


def _format_taipei_ts(ts: str | None) -> str:
    if not ts:
        return "-"
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")
    except ValueError:
        return format_taipei_datetime(ts) or ts


def _format_taipei_list_ts(ts: str | None) -> str:
    if not ts:
        return "-"
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(ts)[:19]


def _total_llm_ms(trace: dict) -> int | None:
    entries = trace.get("usage_by_iteration") or []
    if not entries:
        return 0 if (trace.get("iterations") or 0) == 0 else None
    durations = [
        u["duration_ms"]
        for u in entries
        if isinstance(u, dict)
        and isinstance(u.get("duration_ms"), (int, float))
        and not isinstance(u.get("duration_ms"), bool)
    ]
    if not durations:
        return None
    return int(sum(durations))


def _first_llm_started_at(trace: dict) -> str | None:
    for entry in trace.get("usage_by_iteration") or []:
        if isinstance(entry, dict):
            started_at = entry.get("started_at")
            if isinstance(started_at, str) and started_at.strip():
                return started_at
    return None


def _print_table(traces: list[dict]) -> None:
    if not traces:
        print("(no traces)")
        return
    header = (
        f"{'ts (UTC+8)':<20} {'llm_start (UTC+8)':<20} {'trace_id':<14} {'chat_id':<18} "
        f"{'outcome':<24} {'prompt':>7} {'completion':>10} {'iter':>4} {'#tools':>6} "
        f"{'llm_ms':>7} {'total_ms':>9}  user_message"
    )
    print(header)
    for t in traces:
        usage = t.get("usage") or {}
        preview = _truncate_preview(t.get("user_message"))
        llm_ms = _total_llm_ms(t)
        llm_ms_str = str(llm_ms) if llm_ms is not None else "-"
        ts_str = _format_taipei_list_ts(t.get("ts"))
        llm_start_str = _format_taipei_list_ts(_first_llm_started_at(t))
        print(
            f"{ts_str:<20} {llm_start_str:<20} {t.get('trace_id', ''):<14} {t.get('chat_id', ''):<18} "
            f"{t.get('outcome', ''):<24} "
            f"{usage.get('prompt_tokens', 0):>7} {usage.get('completion_tokens', 0):>10} "
            f"{t.get('iterations', 0):>4} {len(t.get('tools') or []):>6} "
            f"{llm_ms_str:>7} {t.get('total_ms', 0):>9}  "
            f"{preview}"
        )


def _format_receipt(trace: dict) -> str:
    usage = trace.get("usage") or {}
    prompt_tok = usage.get("prompt_tokens", 0)
    completion_tok = usage.get("completion_tokens", 0)
    total_tok = usage.get("total_tokens", prompt_tok + completion_tok)
    ts = trace.get("ts") or ""
    taipei_ts = _format_taipei_ts(ts)
    llm_ms = _total_llm_ms(trace)
    llm_part = f"{llm_ms}ms" if llm_ms is not None else "-"

    lines = [
        f"=== Trace Receipt: {trace.get('trace_id', '-')} ===",
        f"Time    : {taipei_ts} (UTC: {ts or '-'})",
        f"Chat    : {trace.get('chat_id', '-')} | Outcome: {trace.get('outcome', '-')} | Model: {trace.get('model') or '-'}",
        f"Latency : {trace.get('total_ms', 0)}ms (LLM {llm_part}) | Tokens: {prompt_tok} prompt + {completion_tok} completion = {total_tok} total",
        "",
        "[User]",
        str(trace.get("user_message") or ""),
        "",
        "[Route]",
        f"fast_path     : {bool(trace.get('fast_path'))}",
    ]

    hits = trace.get("playbook_hits") or []
    if hits:
        hits_str = ", ".join(
            f"{h.get('source', '?')} ({h.get('score', 0):.2f})"
            if isinstance(h.get("score"), (int, float))
            else f"{h.get('source', '?')} ({h.get('score', '?')})"
            for h in hits
        )
    else:
        hits_str = "(none)"
    lines.append(f"playbook_hits : {hits_str}")
    lines.append(
        f"history       : {trace.get('history_msg_count', 0)} msgs "
        f"({trace.get('history_char_count', 0)} chars)"
    )

    lines.extend(["", "[Timeline]"])
    llm_by_iter: dict[int, list[dict]] = {}
    for idx, entry in enumerate(trace.get("usage_by_iteration") or [], start=1):
        it = entry.get("iteration") or idx
        llm_by_iter.setdefault(int(it), []).append(entry)

    tools_by_iter: dict[int, list[dict]] = {}
    for tool in trace.get("tools") or []:
        it = tool.get("iteration") or 1
        tools_by_iter.setdefault(int(it), []).append(tool)

    all_iters = sorted(set(llm_by_iter) | set(tools_by_iter))
    if not all_iters:
        lines.append("  (no LLM or tool steps)")
    else:
        for it in all_iters:
            llm_entries = llm_by_iter.get(it, [])
            for u in llm_entries:
                dur_str = f"{u['duration_ms']}ms" if "duration_ms" in u else "?ms"
                started_raw = u.get("started_at")
                started_part = (
                    f" @ {_format_taipei_list_ts(started_raw)}"
                    if isinstance(started_raw, str) and started_raw.strip()
                    else ""
                )
                if u.get("action") == "error" or u.get("event"):
                    event = u.get("event") or "error"
                    status = u.get("status_code")
                    status_part = f" status={status}" if status is not None else ""
                    err_text = u.get("error") or ""
                    lines.append(
                        f"  #{it} LLM ERROR{started_part} ({dur_str} | {event}{status_part}) {err_text}".rstrip()
                    )
                else:
                    action_part = f" | {u['action']}" if u.get("action") else ""
                    lines.append(
                        f"  #{it} LLM{started_part} ({dur_str} | {u.get('prompt', 0)}→{u.get('completion', 0)} tok{action_part})"
                    )

            iter_tools = tools_by_iter.get(it, [])
            if iter_tools and not llm_entries:
                lines.append(f"  #{it} (no LLM call)")

            for tool in iter_tools:
                status = "ok" if tool.get("ok") else "FAIL"
                dur = tool.get("duration_ms", "?")
                size = tool.get("result_size")
                size_part = f", size={size}" if size is not None else ""
                lines.append(
                    f"  -> {tool.get('name', '?')}({tool.get('args', '')}) -> {status} ({dur}ms{size_part})"
                )
                if tool.get("date_range"):
                    lines.append(f"     date_range: {tool['date_range']}")
                evidence = tool.get("evidence_preview")
                if evidence:
                    for item in evidence:
                        pub = item.get("published_at") or "?"
                        sym = item.get("symbol") or ""
                        src = item.get("source") or ""
                        hl = item.get("headline") or ""
                        sym_part = f" [{sym}]" if sym else ""
                        src_part = f"{src}: " if src else ""
                        lines.append(f"     - [{pub}]{sym_part} {src_part}{hl}")
                else:
                    if tool.get("published_dates"):
                        lines.append(f"     published_dates: {', '.join(tool['published_dates'])}")
                    if tool.get("summary_preview"):
                        lines.append(f"     preview: {tool['summary_preview']}")
                if tool.get("error"):
                    lines.append(f"     error: {tool['error']}")

    lines.extend(["", "[Reply]"])
    reply = trace.get("reply")
    if reply is None:
        lines.append(
            f"（舊版 trace 未記錄回覆全文，reply_char_count={trace.get('reply_char_count', 0)}）"
        )
    else:
        lines.append(str(reply))

    return "\n".join(lines)


def _cmd_list(args: argparse.Namespace) -> int:
    traces = get_backend().list_traces(chat_id=args.chat_id, since=args.since, limit=args.limit)
    if args.json:
        print(json.dumps(traces, ensure_ascii=False, indent=2, default=str))
    else:
        _print_table(traces)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    if args.latest and args.trace_id is not None:
        print("Error: cannot specify both trace_id and --latest", file=sys.stderr)
        return 2
    if not args.latest and args.trace_id is None:
        print("Error: specify either <trace_id> or --latest", file=sys.stderr)
        return 2

    backend = get_backend()
    if args.latest:
        traces = backend.list_traces(chat_id=args.chat_id, limit=1)
        trace = traces[0] if traces else None
    else:
        trace = backend.get_trace(args.trace_id, chat_id=args.chat_id)

    if trace is None:
        target = "--latest" if args.latest else args.trace_id
        print(f"Trace not found: {target}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(trace, ensure_ascii=False, indent=2, default=str))
    else:
        print(_format_receipt(trace))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent.trace", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="列出 request trace")
    list_parser.add_argument("--chat-id", default=None, help="限定 chat_id")
    list_parser.add_argument("--since", default=None, help="限定 ts >= ISO8601 時間字串")
    list_parser.add_argument("--limit", type=int, default=50, help="最多筆數（預設 50）")
    list_parser.add_argument("--json", action="store_true", help="輸出完整 JSON 紀錄")
    list_parser.set_defaults(func=_cmd_list)

    show_parser = subparsers.add_parser("show", help="顯示單筆 trace 完整收據時間線")
    show_parser.add_argument("trace_id", nargs="?", default=None, help="要查詢的 trace_id")
    show_parser.add_argument("--latest", action="store_true", help="顯示最新一筆 trace")
    show_parser.add_argument("--chat-id", default=None, help="限定 chat_id")
    show_parser.add_argument("--json", action="store_true", help="輸出完整 JSON 紀錄")
    show_parser.set_defaults(func=_cmd_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
