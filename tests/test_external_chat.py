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
    assert "4-Step Gate Workflow" in text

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
    assert "Write-Output $out" in ps1


def test_gate_rejects_invalid_json_and_unsafe_paths(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import execute_gate

    ok, out = execute_gate("{bad json", root=tmp_path, run_commit=False)
    assert not ok and json.loads(out)["status"] == "REJECTED"

    for bad_path in ("../outside.py", ".git/config", ".env", "C:/Windows/win.ini"):
        payload = json.dumps({"action": "slice", "files": [bad_path]})
        ok, out = execute_gate(payload, root=tmp_path, run_commit=False)
        assert not ok and json.loads(out)["status"] == "REJECTED"


def test_gate_executes_slice_and_atomic_patch(tmp_path: Path, monkeypatch) -> None:
    import json

    from external_chat import ai_gate

    target = tmp_path / "app.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")

    ok, sliced = ai_gate.execute_gate(json.dumps({"action": "slice", "files": ["app.py"]}), root=tmp_path, run_commit=False)
    assert ok and "### app.py (2L)" in sliced and "   1 | x = 1" in sliced

    # Failed match rolls back all edits atomically
    bad_patch = json.dumps({
        "action": "patch",
        "message": "Update app",
        "edits": [
            {"file": "app.py", "old": "x = 1", "new": "x = 10"},
            {"file": "app.py", "old": "NONEXISTENT", "new": "z = 3"},
        ],
    })
    ok, err = ai_gate.execute_gate(bad_patch, root=tmp_path, run_commit=False)
    assert not ok and "REJECTED" in err
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 2\n"

    # Valid patch applies edits and invokes apply_patch
    commits: list[tuple[Path, str]] = []
    monkeypatch.setattr(ai_gate, "_run_apply_patch", lambda r, m, wf: (commits.append((r, m)) or True, "OK"))
    good_patch = json.dumps({"action": "patch", "message": "Bump x", "edits": [{"file": "app.py", "old": "x = 1", "new": "x = 42"}]})
    ok, res = ai_gate.execute_gate(good_patch, root=tmp_path, run_commit=True)
    assert ok and json.loads(res)["status"] == "APPLIED"
    assert target.read_text(encoding="utf-8") == "x = 42\ny = 2\n"
    assert commits == [(tmp_path.resolve(), "Bump x")]
    assert "external_chat.ai_gate" in Path("gate.bat").read_text(encoding="utf-8")


def test_gate_single_instance_per_repo_lock(tmp_path: Path) -> None:
    from external_chat.ai_gate import acquire_repo_lock

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()

    lock_a1 = acquire_repo_lock(repo_a)
    assert lock_a1 is not None and lock_a1.exists()
    assert acquire_repo_lock(repo_a) is None

    lock_b = acquire_repo_lock(repo_b)
    assert lock_b is not None and lock_b.exists()

    lock_a1.unlink()
    lock_b.unlink()
    lock_a2 = acquire_repo_lock(repo_a)
    assert lock_a2 is not None
    lock_a2.unlink()
