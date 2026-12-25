"""Deterministic tests for standalone external_chat CLI."""
from pathlib import Path

from external_chat.handoff import MAX_HANDOFF_LINES, build_handoff
from external_chat.repo_map import build_repo_map
from external_chat.slice import build_slice
from external_chat.sync import sync_memory


def test_sync_memory_copies_master_rules(tmp_path: Path) -> None:
    synced = sync_memory(target_dir=tmp_path)
    assert synced.is_file()
    text = synced.read_text(encoding="utf-8")
    assert "User-Driven Direction" in text
    assert "4-Step Patch Workflow" in text

def test_repo_map_excludes_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")
    (tmp_path / ".ruff_cache").mkdir()
    (tmp_path / ".ruff_cache" / "cached").write_text("x", encoding="utf-8")
    (tmp_path / "src.py").write_text("print(1)\n", encoding="utf-8")
    out = build_repo_map(tmp_path)
    assert "src.py (1L)" in out
    assert ".git" not in out
    assert ".ruff_cache" not in out

def test_handoff_enforces_line_cap_and_embeds_rules(tmp_path: Path) -> None:
    for i in range(80):
        (tmp_path / f"file_{i:02d}.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".hitch").mkdir()
    (tmp_path / ".hitch" / "CURRENT_WORK.md").write_text("- [ ] Finish task\n", encoding="utf-8")
    handoff = build_handoff(tmp_path)
    assert len(handoff.splitlines()) <= MAX_HANDOFF_LINES
    assert "User-Driven Direction" in handoff
    assert "Finish task" in handoff

def test_slice_formats_existing_and_missing_files(tmp_path: Path) -> None:
    sample = tmp_path / "demo.py"
    sample.write_text("a = 1\nb = 2\n", encoding="utf-8")
    out = build_slice(["demo.py", "missing.py"], root=tmp_path)
    assert "### demo.py (2L)" in out
    assert "   1 | a = 1" in out
    assert "### missing.py\n(File not found)" in out


def test_apply_patch_script_exists_and_enforces_lock():
    ps1 = Path("apply_patch.ps1").read_text(encoding="utf-8")
    assert "-AllowWorkflowEdit" in ps1
    assert "session_log.md" in ps1
