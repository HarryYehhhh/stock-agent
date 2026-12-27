#!/usr/bin/env python3
"""Assemble changelog fragment files into docs/CHANGELOG.md.

Uses Python standard library only so GitHub Actions runners can execute it
directly with system ``python3`` without installing virtualenvs or packages.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MARKER = "<!-- 新條目從這裡開始 -->"
MARKER_LINE_RE = re.compile(rf"^[ \t]*{re.escape(MARKER)}[ \t]*$", re.MULTILINE)
IGNORED_FILENAMES = {"readme.md"}


def _collect_fragments(fragments_dir: Path) -> list[Path]:
    if not fragments_dir.exists():
        return []
    candidates = [
        path
        for path in fragments_dir.iterdir()
        if path.is_file()
        and path.suffix == ".md"
        and not path.name.startswith(".")
        and path.name.lower() not in IGNORED_FILENAMES
    ]
    return sorted(candidates, key=lambda p: p.name, reverse=True)


def merge_fragments(fragments_dir: Path, changelog_path: Path) -> int:
    """Merge markdown fragments into changelog_path below MARKER.

    Returns the number of fragment files processed and removed.
    Raises FileNotFoundError if changelog_path does not exist when fragments exist.
    Raises ValueError if MARKER is missing from changelog_path (no fragments deleted).
    """
    fragments = _collect_fragments(fragments_dir)
    if not fragments:
        return 0

    if not changelog_path.is_file():
        raise FileNotFoundError(f"Changelog file not found: {changelog_path}")

    changelog_text = changelog_path.read_text(encoding="utf-8")
    marker_match = MARKER_LINE_RE.search(changelog_text)
    if marker_match is None:
        raise ValueError(f"Marker line {MARKER!r} not found in {changelog_path}")

    entries: list[str] = []
    for fragment in fragments:
        content = fragment.read_text(encoding="utf-8").strip()
        if content:
            entries.append(content)

    if entries:
        before = changelog_text[: marker_match.end()]
        after = changelog_text[marker_match.end() :].lstrip("\r\n")
        joined = "\n\n".join(entries)
        if after:
            updated = f"{before}\n\n{joined}\n\n{after}"
        else:
            updated = f"{before}\n\n{joined}\n"
        changelog_path.write_text(updated, encoding="utf-8")

    for fragment in fragments:
        fragment.unlink()

    return len(fragments)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Merge markdown fragments from docs/changelog.d/ into docs/CHANGELOG.md "
            "below the insertion marker and delete merged fragments."
        )
    )
    parser.add_argument(
        "--fragments-dir",
        type=Path,
        default=Path("docs/changelog.d"),
        help="Directory containing changelog fragment markdown files (default: docs/changelog.d)",
    )
    parser.add_argument(
        "--changelog",
        type=Path,
        default=Path("docs/CHANGELOG.md"),
        help="Target CHANGELOG.md file path (default: docs/CHANGELOG.md)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        count = merge_fragments(args.fragments_dir, args.changelog)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if count == 0:
        print("No changelog fragments found.")
    else:
        print(f"Assembled {count} changelog fragment(s) into {args.changelog}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
