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
    out = build_slice(["demo.py", "demo.py:2-2", "missing.py"], root=tmp_path)
    assert "### demo.py (2L)" in out and "### demo.py:2-2" in out and "   2 | b = 2" in out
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
    good_patch = json.dumps({
        "action": "patch",
        "message": "Bump x",
        "edits": [
            {"file": "app.py", "old": "x = 1", "new": "x = 42"},
            {"file": "tests/test_app.py", "create": True, "old": "", "new": "def test_ok(): assert True\n"},
        ],
    })
    ok, res = ai_gate.execute_gate(good_patch, root=tmp_path, run_commit=True)
    assert ok and json.loads(res)["status"] == "APPLIED"
    assert target.read_text(encoding="utf-8") == "x = 42\ny = 2\n"
    assert commits == [(tmp_path.resolve(), "Bump x")]
    assert "external_chat.ai_gate" in Path("gate.bat").read_text(encoding="utf-8")
    gui_src = Path("external_chat/ai_gate.py").read_text(encoding="utf-8")
    from external_chat import APP_NAME, APP_VERSION
    assert APP_NAME == "ChatGate" and APP_VERSION.startswith("v")
    assert 'disabledforeground="#ffffff"' in gui_src and "AI_GATE_GEOMETRY" in gui_src and "sync_exec_buttons" in gui_src and 'dlg.title("Setup")' in gui_src


def test_gate_requires_paired_test_for_runtime_py_edits(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import execute_gate

    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    untested = json.dumps({"id": "P1", "action": "patch", "message": "No test", "edits": [{"file": "app.py", "old": "x = 1", "new": "x = 2"}]})
    ok, out = execute_gate(untested, root=tmp_path, run_commit=False)
    payload = json.loads(out)
    assert not ok and payload["status"] == "REJECTED" and payload["id"] == "P1"
    assert "tests/test_*.py" in payload["error"]


def test_gate_slices_utf8_bom_and_relative_blueprint_link(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import execute_gate

    bp_dir = tmp_path / "bp_repo"
    bp_dir.mkdir()
    (bp_dir / "README.md").write_text("# Blueprint\n", encoding="utf-8")
    repo = tmp_path / "impl_repo"
    (repo / ".hitch").mkdir(parents=True)
    (repo / ".hitch" / "blueprint_link.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"blueprint_root": "../bp_repo"}).encode("utf-8"))

    ok, out = execute_gate(json.dumps({"id": "S1", "repo": "impl_repo", "action": "slice", "files": ["@blueprint/README.md"]}), root=repo, run_commit=False)
    assert ok and "### [S1] (repo: impl_repo)" in out and "# Blueprint" in out

    # Wrong repo name is rejected immediately
    ok, err = execute_gate(json.dumps({"id": "S2", "repo": "wrong_repo", "action": "slice", "files": ["@blueprint/README.md"]}), root=repo, run_commit=False)
    err_obj = json.loads(err)
    assert not ok and err_obj["status"] == "REJECTED" and "Repository mismatch" in err_obj["error"]

    # Handoff includes BLUEPRINT_MAP with @blueprint/ paths when linked
    ho = build_handoff(repo)
    assert "BLUEPRINT_MAP (@blueprint/ -> bp_repo):" in ho
    assert "- @blueprint/README.md (1L)" in ho


def test_gate_run_api_turn_extracts_fenced_json_and_executes(tmp_path: Path) -> None:
    import io
    import json

    from external_chat.ai_gate import run_api_turn

    (tmp_path / "hello.py").write_text("a = 1\n", encoding="utf-8")
    history: list[dict[str, str]] = []
    f3 = chr(96) * 3

    def fake_open(_req, timeout=120):
        payload = json.dumps({"id": "S1", "action": "slice", "files": ["hello.py"]})
        resp_text = f"Sure!\n{f3}json\n{payload}\n{f3}"
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": resp_text}}]}).encode())

    ok, reply, out = run_api_turn("Inspect hello.py", "local", history, tmp_path, run_commit=False, opener=fake_open)
    assert ok and "### hello.py (1L)" in out and "S1" in reply and len(history) == 2
    from external_chat.ai_gate import INPUT_PLACEHOLDER, format_clipboard_outbound

    bad_ok, _, bad_out = run_api_turn(INPUT_PLACEHOLDER, "local", history, tmp_path, run_commit=False, opener=fake_open)
    assert not bad_ok and "Empty API prompt" in bad_out
    assert format_clipboard_outbound("### [S1]").startswith("Gate result attached")
    assert format_clipboard_outbound("# External Chat Assistant Rules\nx").startswith("# External Chat Assistant Rules")
    assert "# Handoff:" in history[0]["content"]


def test_gate_single_instance_per_repo_lock(tmp_path: Path) -> None:
    from external_chat.ai_gate import acquire_repo_lock

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()

    lock_a1 = acquire_repo_lock(repo_a, replace_existing=False)
    assert lock_a1 is not None and lock_a1.exists()
    assert acquire_repo_lock(repo_a, replace_existing=False) is None

    lock_b = acquire_repo_lock(repo_b)
    assert lock_b is not None and lock_b.exists()

    lock_a1.unlink()
    lock_b.unlink()
    lock_a2 = acquire_repo_lock(repo_a)
    assert lock_a2 is not None
    lock_a2.unlink()


def test_panes_place_buttons_below_text_boxes() -> None:
    src = Path("external_chat/ai_gate.py").read_text(encoding="utf-8")
    clip_sec = src.split("clip_frame = tk.Frame(work_host)", 1)[1].split("api_frame = tk.Frame(work_host)", 1)[0]
    api_sec = src.split("api_frame = tk.Frame(work_host)", 1)[1].split("def switch_mode", 1)[0]
    assert 'clip_split = tk.PanedWindow(clip_frame, orient="vertical"' in clip_sec
    assert 'api_split = tk.PanedWindow(api_frame, orient="vertical"' in api_sec
    assert 'in_bar.pack(side="bottom"' in clip_sec and 'out_bar.pack(side="bottom"' in clip_sec and 'minsize=215' in clip_sec
    assert 'chat_btn_bar.pack(side="bottom"' in api_sec and 'width=15' in clip_sec and 'minsize=215' in api_sec


def test_auto_execute_hides_input_box() -> None:
    src = Path("external_chat/ai_gate.py").read_text(encoding="utf-8")
    sync = src.split("def sync_exec_buttons() -> None:", 1)[1].split("    sync_exec_buttons()\n", 1)[0]
    reset, rest = sync.split("if auto_exec_var.get():", 1)
    checked, unchecked = rest.split("        else:\n", 1)
    assert "in_box)" in reset and "w.pack_forget()" in reset
    assert "in_box.pack(" not in checked and "clip_split.forget(clip_top)" in checked
    assert "in_box.pack(" in unchecked and "clip_split.add(clip_top" in unchecked
    assert src.count("in_box.pack(") == 1


def test_app_version_correlates_with_git_commits(tmp_path: Path) -> None:
    from external_chat import APP_VERSION, get_app_version

    assert APP_VERSION.startswith("v0.1.")
    assert get_app_version(tmp_path) == "v0.1.0"


def test_gate_backticks_and_error_log(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import execute_gate

    f3 = chr(96) * 3
    doc = tmp_path / "README.md"
    doc.write_text("old\n", encoding="utf-8")
    pkt = json.dumps({"id": "P-TICKS", "action": "patch", "message": "ticks", "edits": [{"file": "README.md", "old": "old", "new": f"{f3}py\nx=1\n{f3}"}]})
    ok, res = execute_gate(pkt, root=tmp_path, run_commit=False)
    assert ok and json.loads(res)["status"] == "APPLIED" and f3 in doc.read_text(encoding="utf-8")
    ok2, _ = execute_gate("{broken", root=tmp_path, run_commit=False)
    assert not ok2 and "Malformed JSON" in (tmp_path / ".hitch" / "gate_errors.log").read_text(encoding="utf-8")


def test_gate_api_auto_retries_malformed_json(tmp_path: Path) -> None:
    import io
    import json

    from external_chat.ai_gate import run_api_turn

    (tmp_path / "note.txt").write_text("hi\n", encoding="utf-8")
    calls = {"n": 0}
    hist: list[dict[str, str]] = []

    def flaky_open(_req, timeout=120):
        calls["n"] += 1
        txt = '{"id": "S-R", "bad": ' if calls["n"] == 1 else json.dumps({"id": "S-R", "action": "slice", "files": ["note.txt"]})
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": txt}}]}).encode())

    ok, _reply, out = run_api_turn("Read note.txt", "local", hist, tmp_path, run_commit=False, opener=flaky_open)
    assert ok and calls["n"] == 2 and "### note.txt" in out


def test_gate_downloads_watcher_and_file_ingestion(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import (
        _parse_dropped_file_candidate,
        execute_gate,
        poll_downloads_folder,
    )

    repo = tmp_path / "my_repo"
    repo.mkdir()
    (repo / "hello.txt").write_text("world\n", encoding="utf-8")
    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir()
    seen: dict[str, float] = {}
    other = dl_dir / "slice-OTHER.json"
    other.write_text(json.dumps({"id": "S-O", "repo": "other", "action": "slice", "files": ["hello.txt"]}), encoding="utf-8")
    assert poll_downloads_folder(dl_dir, repo, seen)[:2] == ("mismatch", "other") and other.exists()
    good = dl_dir / "slice-01.json"
    good.write_text(json.dumps({"id": "S-DL", "repo": "my_repo", "action": "slice", "files": ["hello.txt"]}), encoding="utf-8")
    st, raw, matched = poll_downloads_folder(dl_dir, repo, seen)
    assert st == "ok" and matched == good and not good.exists()
    archived = list((repo / ".hitch" / "processed_packets").glob("*slice-01.json"))
    assert len(archived) == 1 and _parse_dropped_file_candidate(archived[0].as_uri()) == archived[0].resolve()
    assert execute_gate(raw, root=repo, run_commit=False)[0]
    src = Path("external_chat/ai_gate.py").read_text(encoding="utf-8")
    assert "read_clipboard_file_text" in src and "_enable_win32_file_drop" in src and "Watch Downloads" in src and "Load .json" in src and "_poll_downloads_tick" in src and "S110" in src


def test_gate_sentinel_adapter_executes_and_rejects_truncation(tmp_path: Path) -> None:
    import json

    from external_chat.ai_gate import execute_gate

    f3, bs = chr(96) * 3, chr(92)
    old_line = f'p = "C:{bs}old{bs}path"'
    new_line = f'p = "C:{bs}new{bs}path"'
    (tmp_path / "win.py").write_text(old_line + "\n", encoding="utf-8")
    ok_s, out_s = execute_gate("===ACTION===\nslice\n===ID===\nS-M1\n===FILES===\nwin.py\n===END===", root=tmp_path, run_commit=False)
    assert ok_s and "### [S-M1]" in out_s and "win.py" in out_s
    bad_p = "===ACTION===\npatch\n===ID===\nP-CUT\n===MESSAGE===\ncut\n===EDIT===\n===FILE===\nwin.py\n===OLD===\nx\n===NEW===\ny"
    ok_b, err_b = execute_gate(bad_p, root=tmp_path, run_commit=False)
    assert not ok_b and "missing ===END===" in json.loads(err_b)["error"]
    good_p = f"===ACTION===\npatch\n===ID===\nP-M1\n===SKIP_TEST_CHECK===\ntrue\n===MESSAGE===\nraw\n===EDIT===\n===FILE===\nwin.py\n===OLD===\n{old_line}\n===NEW===\n{new_line}\n# {f3}ticks{f3}\n===END==="
    ok_p, res_p = execute_gate(good_p, root=tmp_path, run_commit=False)
    assert ok_p and json.loads(res_p)["status"] == "APPLIED" and f3 in (tmp_path / "win.py").read_text(encoding="utf-8")
    ok_d, res_d = execute_gate("===ACTION===\ndone\n===ID===\nD-1\n===SUMMARY===\nAll items finished.\n===END===", root=tmp_path, run_commit=False)
    assert ok_d and json.loads(res_d) == {"repo": tmp_path.name, "id": "D-1", "status": "DONE", "summary": "All items finished."}
    from external_chat.ai_gate import _build_api_system_prompt
    assert '"action": "done"' in _build_api_system_prompt(tmp_path)
    from external_chat.ai_gate import summarize_work_progress
    (tmp_path / ".hitch").mkdir(exist_ok=True)
    (tmp_path / ".hitch" / "CURRENT_WORK.md").write_text("- [x] First step\n- [ ] Second step\n", encoding="utf-8")
    assert summarize_work_progress(tmp_path) == (1, 2, "Second step")
    ok_premature, err_premature = execute_gate("===ACTION===\ndone\n===ID===\nD-2\n===SUMMARY===\nDone early.\n===END===", root=tmp_path, run_commit=False)
    assert not ok_premature and "unchecked item(s)" in json.loads(err_premature)["error"]
    (tmp_path / ".hitch" / "CURRENT_WORK.md").write_text("- [x] First step\n- [x] Second step\n", encoding="utf-8")
    ok_admit, err_admit = execute_gate("Still open from Stage 5:\n- item A\n===ACTION===\ndone\n===ID===\nD-3\n===SUMMARY===\nDone.\n===END===", root=tmp_path, run_commit=False)
    assert not ok_admit and "unfinished/open work" in json.loads(err_admit)["error"]
    gui_src = Path("external_chat/ai_gate.py").read_text(encoding="utf-8")
    assert "stop_loop_evt" in gui_src and "AUTO-LOOP COMPLETE" in gui_src and '"status": "DONE"' in gui_src
    assert "tele_bar" in gui_src and "_tick_spinner" in gui_src and "set_telemetry" in gui_src
    assert "patches_applied" in gui_src and "COMPLETE — Finished in" in gui_src
    assert "save_repo_ui_config" in gui_src and "_open_checklist_modal" in gui_src
    assert "copy_all_chat" in gui_src and "turn_retries = 0 if auto_loop_var.get() else 2" in gui_src and "REPAIRING — Gate rejected" in gui_src
    assert "restart_app" in gui_src and 'text="Restart"' in gui_src
    assert "build_audit_report" in gui_src and 'text="Audit Report"' in gui_src
    from external_chat.ai_gate import build_audit_report
    rep = build_audit_report(tmp_path, run_pytest=False)
    assert "# Progress & Audit Report:" in rep and "2/2 completed" in rep
