"""Unit tests for scripts/merge_changelog_fragments.py and CI workflow YAML."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "merge_changelog_fragments.py"
AUTO_MERGE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "auto-merge.yml"
ASSEMBLE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "assemble-changelog.yml"


def _load_script_module():
    spec = importlib.util.spec_from_file_location("merge_changelog_fragments", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SAMPLE_CHANGELOG = """# CHANGELOG

Harness 執行記錄。

---

<!-- 新條目從這裡開始 -->

## 2026-12-20 — existing-entry — evaluator — ✅ Pass
- 備註：既有條目
"""


def test_empty_directory_is_noop(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 0
    assert changelog.read_text(encoding="utf-8") == SAMPLE_CHANGELOG


def test_missing_fragments_dir_is_noop(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "does-not-exist"
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 0
    assert changelog.read_text(encoding="utf-8") == SAMPLE_CHANGELOG


def test_only_readme_and_dotfiles_ignored(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "README.md").write_text("# Docs\n", encoding="utf-8")
    (frag_dir / ".gitkeep").write_text("", encoding="utf-8")
    (frag_dir / ".hidden.md").write_text("## hidden\n", encoding="utf-8")
    (frag_dir / "notes.txt").write_text("ignored non-md\n", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 0
    assert changelog.read_text(encoding="utf-8") == SAMPLE_CHANGELOG
    assert (frag_dir / "README.md").exists()
    assert (frag_dir / ".gitkeep").exists()
    assert (frag_dir / ".hidden.md").exists()
    assert (frag_dir / "notes.txt").exists()


def test_single_fragment_inserted_and_deleted(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "README.md").write_text("# Docs\n", encoding="utf-8")
    frag = frag_dir / "2026-12-27-feature-a.md"
    frag.write_text(
        "\n\n## 2026-12-27 — feature-a — evaluator — ✅ Pass\n- 備註：新功能 A\n\n",
        encoding="utf-8",
    )

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 1
    assert not frag.exists()
    assert (frag_dir / "README.md").exists()

    expected = """# CHANGELOG

Harness 執行記錄。

---

<!-- 新條目從這裡開始 -->

## 2026-12-27 — feature-a — evaluator — ✅ Pass
- 備註：新功能 A

## 2026-12-20 — existing-entry — evaluator — ✅ Pass
- 備註：既有條目
"""
    assert changelog.read_text(encoding="utf-8") == expected


def test_multiple_fragments_reverse_sorted_and_deleted(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "2026-12-26-older.md").write_text("## 2026-12-26 — older", encoding="utf-8")
    (frag_dir / "2026-12-27-beta.md").write_text("## 2026-12-27 — beta", encoding="utf-8")
    (frag_dir / "2026-12-27-alpha.md").write_text("## 2026-12-27 — alpha", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 3
    assert list(frag_dir.iterdir()) == []

    result = changelog.read_text(encoding="utf-8")
    idx_marker = result.index(mod.MARKER)
    idx_beta = result.index("## 2026-12-27 — beta")
    idx_alpha = result.index("## 2026-12-27 — alpha")
    idx_older = result.index("## 2026-12-26 — older")
    idx_existing = result.index("## 2026-12-20 — existing-entry")
    assert idx_marker < idx_beta < idx_alpha < idx_older < idx_existing


def test_idempotent_when_run_twice(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "2026-12-27-once.md").write_text("## 2026-12-27 — once", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    first = mod.merge_fragments(frag_dir, changelog)
    after_first = changelog.read_text(encoding="utf-8")
    second = mod.merge_fragments(frag_dir, changelog)
    after_second = changelog.read_text(encoding="utf-8")

    assert first == 1
    assert second == 0
    assert after_first == after_second


def test_missing_marker_fails_fast_and_preserves_fragments(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    frag = frag_dir / "2026-12-27-keep-me.md"
    frag.write_text("## 2026-12-27 — keep-me", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    original = "# CHANGELOG\n\nNo marker here.\n"
    changelog.write_text(original, encoding="utf-8")

    with pytest.raises(ValueError, match="Marker"):
        mod.merge_fragments(frag_dir, changelog)

    assert frag.exists()
    assert changelog.read_text(encoding="utf-8") == original

    # Also verify CLI returns non-zero exit code and preserves fragment
    exit_code = mod.main(["--fragments-dir", str(frag_dir), "--changelog", str(changelog)])
    assert exit_code != 0
    assert frag.exists()
    assert changelog.read_text(encoding="utf-8") == original


def test_whitespace_only_fragment_removed_without_modifying_changelog(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    blank = frag_dir / "2026-12-27-blank.md"
    blank.write_text("   \n\n\t  \n", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 1
    assert not blank.exists()
    assert changelog.read_text(encoding="utf-8") == SAMPLE_CHANGELOG


def test_mixed_blank_and_valid_fragments(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    blank = frag_dir / "2026-12-27-z-blank.md"
    blank.write_text(" \n ", encoding="utf-8")
    valid = frag_dir / "2026-12-27-a-valid.md"
    valid.write_text("## 2026-12-27 — valid", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 2
    assert not blank.exists()
    assert not valid.exists()
    result = changelog.read_text(encoding="utf-8")
    assert f"{mod.MARKER}\n\n## 2026-12-27 — valid\n\n## 2026-12-20" in result


def test_changelog_with_empty_body_after_marker(tmp_path: Path):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "2026-12-27-first.md").write_text("## 2026-12-27 — first", encoding="utf-8")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(f"# CHANGELOG\n\n{mod.MARKER}\n", encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 1
    assert changelog.read_text(encoding="utf-8") == (
        f"# CHANGELOG\n\n{mod.MARKER}\n\n## 2026-12-27 — first\n"
    )


def test_inline_marker_in_header_does_not_break_header_and_inserts_at_standalone_line(
    tmp_path: Path,
):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    frag = frag_dir / "2026-12-27-inline-regression.md"
    frag.write_text("## 2026-12-27 — inline-regression — evaluator — ✅ Pass", encoding="utf-8")

    header_line = f"說明：自動彙整至本檔（`{mod.MARKER}` 正下方）並刪除碎片檔。"
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        f"# CHANGELOG\n\n{header_line}\n\n---\n\n{mod.MARKER}\n\n## 2026-12-20 — existing\n",
        encoding="utf-8",
    )

    count = mod.merge_fragments(frag_dir, changelog)

    assert count == 1
    assert not frag.exists()
    result = changelog.read_text(encoding="utf-8")
    assert header_line in result
    assert (
        f"---\n\n{mod.MARKER}\n\n## 2026-12-27 — inline-regression — evaluator — ✅ Pass\n\n## 2026-12-20 — existing\n"
        in result
    )


def test_only_inline_marker_without_standalone_line_fails_fast_and_preserves_fragments(
    tmp_path: Path,
):
    mod = _load_script_module()
    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    frag = frag_dir / "2026-12-27-must-keep.md"
    frag.write_text("## 2026-12-27 — must-keep", encoding="utf-8")

    original = f"# CHANGELOG\n\n說明：只出現行內 `{mod.MARKER}` 沒有獨立行。\n"
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(original, encoding="utf-8")

    with pytest.raises(ValueError, match="Marker"):
        mod.merge_fragments(frag_dir, changelog)

    assert frag.exists()
    assert changelog.read_text(encoding="utf-8") == original


def test_real_changelog_copy_inserts_below_standalone_marker_line(tmp_path: Path):
    mod = _load_script_module()
    real_changelog = REPO_ROOT / "docs" / "CHANGELOG.md"
    original = real_changelog.read_text(encoding="utf-8")
    original_lines = original.splitlines()

    changelog_copy = tmp_path / "CHANGELOG.md"
    changelog_copy.write_text(original, encoding="utf-8")

    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    frag = frag_dir / "2026-12-27-real-copy.md"
    entry = "## 2026-12-27 — real-copy — evaluator — ✅ Pass\n- 備註：真實複本驗證"
    frag.write_text(entry, encoding="utf-8")

    count = mod.merge_fragments(frag_dir, changelog_copy)

    assert count == 1
    assert not frag.exists()
    updated_lines = changelog_copy.read_text(encoding="utf-8").splitlines()

    standalone_idx = original_lines.index(mod.MARKER)
    # Lines up to and including the standalone marker line remain completely intact
    assert updated_lines[: standalone_idx + 1] == original_lines[: standalone_idx + 1]
    assert updated_lines[standalone_idx + 1] == ""
    assert updated_lines[standalone_idx + 2] == "## 2026-12-27 — real-copy — evaluator — ✅ Pass"
    assert updated_lines[standalone_idx + 3] == "- 備註：真實複本驗證"
    assert updated_lines[standalone_idx + 4] == ""
    assert updated_lines[standalone_idx + 5].startswith("## ")


def test_cli_help_and_execution_with_stdlib_python(tmp_path: Path):
    help_proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "--fragments-dir" in help_proc.stdout
    assert "--changelog" in help_proc.stdout

    frag_dir = tmp_path / "changelog.d"
    frag_dir.mkdir()
    (frag_dir / "2026-12-27-cli.md").write_text("## 2026-12-27 — cli", encoding="utf-8")
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE_CHANGELOG, encoding="utf-8")

    run_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--fragments-dir",
            str(frag_dir),
            "--changelog",
            str(changelog),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_proc.returncode == 0
    assert "## 2026-12-27 — cli" in changelog.read_text(encoding="utf-8")
    assert not (frag_dir / "2026-12-27-cli.md").exists()


def _load_workflow(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_auto_merge_workflow_yaml_structure():
    wf = _load_workflow(AUTO_MERGE_WORKFLOW)
    triggers = wf.get("on") or wf.get(True)
    assert isinstance(triggers, dict)
    assert "check_suite" not in triggers
    assert triggers["pull_request"]["types"] == ["labeled", "synchronize"]

    jobs = wf["jobs"]
    assert set(jobs.keys()) == {"wait-checks", "merge"}

    wait_job = jobs["wait-checks"]
    assert "auto-merge" in wait_job["if"]
    assert wait_job["concurrency"]["cancel-in-progress"] is True
    assert "pull_request.number" in wait_job["concurrency"]["group"]
    wait_step = wait_job["steps"][0]
    assert wait_step["uses"] == "lewagon/wait-on-check-action@v1.3.4"
    assert wait_step["with"]["running-workflow-name"] == "wait-checks"

    merge_job = jobs["merge"]
    assert merge_job["needs"] == "wait-checks"
    assert merge_job["concurrency"] == {
        "group": "auto-merge-main",
        "cancel-in-progress": False,
    }

    steps = merge_job["steps"]
    squash_step = next(s for s in steps if s.get("id") == "squash_merge")
    script = squash_step["with"]["script"]
    assert "pulls.get" in script
    assert "pulls.merge" in script
    assert "mergeable_state === 'dirty'" in script
    assert "issues.createComment" in script
    assert "core.setOutput('merged', 'true')" in script
    assert "core.setOutput('merged', 'false')" in script

    assemble_step = next(s for s in steps if "merge_changelog_fragments.py" in s.get("run", ""))
    assert assemble_step["if"] == "steps.squash_merge.outputs.merged == 'true'"

    dispatch_step = next(
        s for s in steps if "createWorkflowDispatch" in s.get("with", {}).get("script", "")
    )
    assert dispatch_step["if"] == "steps.squash_merge.outputs.merged == 'true'"
    assert "deploy.yml" in dispatch_step["with"]["script"]


def test_assemble_changelog_workflow_yaml_structure():
    wf = _load_workflow(ASSEMBLE_WORKFLOW)
    triggers = wf.get("on") or wf.get(True)
    assert isinstance(triggers, dict)
    assert triggers["push"]["branches"] == ["main"]
    assert "docs/changelog.d/**" in triggers["push"]["paths"]

    assert wf["concurrency"] == {
        "group": "auto-merge-main",
        "cancel-in-progress": False,
    }
    assert wf["permissions"]["contents"] == "write"

    jobs = wf["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    run_steps = [s.get("run", "") for s in job["steps"]]
    assert any("python3 scripts/merge_changelog_fragments.py" in r for r in run_steps)
