"""Tests for pure-stdlib local and Google AI Studio LLM client."""
import io
import json
from pathlib import Path

import pytest

from external_chat.llm_client import (
    GEMINI_MODEL_PRESETS,
    check_llm_connection,
    load_env_config,
    query_llm,
    save_env_config,
)


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def test_save_env_config_protects_gitignore_and_loads_keys(tmp_path: Path) -> None:
    from external_chat.llm_client import GEMINI_KEY_URL
    assert GEMINI_KEY_URL == "https://google.com"
    assert GEMINI_MODEL_PRESETS[0] == "gemma-4-31b-it"
    app_dir = tmp_path / "gate_app"
    app_dir.mkdir()
    app_env = app_dir / ".env"
    repo_b = tmp_path / "repo_b"
    repo_b.mkdir()
    (repo_b / ".env").write_text("GEMINI_API_KEY=stale-bad-key\n", encoding="utf-8")
    save_env_config(repo_b, {"GEMINI_API_KEY": "secret-123", "LOCAL_LLM_BASE_URL": "http://localhost:1234/v1", "AI_GATE_MODE": "API"}, app_env=app_env)
    gi = (app_dir / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gi and ".env.*" in gi
    cfg = load_env_config(repo_b, app_env=app_env)
    assert cfg["GEMINI_API_KEY"] == "secret-123"
    assert cfg["LOCAL_LLM_BASE_URL"] == "http://localhost:1234/v1"
    assert cfg["AI_GATE_MODE"] == "API"


def test_global_config_isolates_across_repos_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    g_env = tmp_path / "home" / ".external_chat" / "global.env"
    repo_harness = tmp_path / "sample_repo"
    repo_other = tmp_path / "other_repo"
    repo_harness.mkdir()
    repo_other.mkdir()
    (repo_other / ".env").write_text("GEMINI_API_KEY=other-repo-key\nLOCAL_LLM_MODEL=wrong-model\n", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "stale-shell-env-key")
    save_env_config(repo_harness, {"GEMINI_API_KEY": "harness-global-key", "LOCAL_LLM_MODEL": "harness-model"}, app_env=g_env)
    cfg_other = load_env_config(repo_other, app_env=g_env)
    cfg_back = load_env_config(repo_harness, app_env=g_env)
    from external_chat.llm_client import save_repo_ui_config
    save_repo_ui_config(repo_harness, {"AI_GATE_MODE": "API", "AI_GATE_VIEW": "Split"})
    save_repo_ui_config(repo_other, {"AI_GATE_MODE": "Clipboard", "AI_GATE_VIEW": "Tabs"})
    cfg_other = load_env_config(repo_other, app_env=g_env)
    cfg_back = load_env_config(repo_harness, app_env=g_env)
    assert cfg_other["GEMINI_API_KEY"] == "harness-global-key"
    assert cfg_other["LOCAL_LLM_MODEL"] == "harness-model"
    assert cfg_other["AI_GATE_MODE"] == "Clipboard" and cfg_other["AI_GATE_VIEW"] == "Tabs"
    assert cfg_back["AI_GATE_MODE"] == "API" and cfg_back["AI_GATE_VIEW"] == "Split"


def test_query_llm_local_and_google_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    g_env = tmp_path / "global.env"
    monkeypatch.setattr("external_chat.llm_client.GLOBAL_ENV_PATH", g_env)
    monkeypatch.setattr("external_chat.llm_client.GLOBAL_CONFIG_DIR", tmp_path)
    save_env_config(tmp_path, {"GEMINI_API_KEY": "AIzaTestKey", "LOCAL_LLM_MODEL": "strata-coder"})
    seen: list[str] = []

    def fake_open(req, timeout=120):
        seen.append(req.full_url)
        if ":generateContent" in req.full_url:
            return _FakeResp(json.dumps({"candidates": [{"content": {"parts": [{"text": '{"action": "slice"}'}]}}]}).encode())
        return _FakeResp(json.dumps({"choices": [{"message": {"content": '{"action": "patch"}'}}]}).encode())

    msgs = [{"role": "user", "content": "handoff"}]
    assert "patch" in query_llm("local", msgs, tmp_path, system_prompt="Return JSON only.", opener=fake_open)
    assert "slice" in query_llm("google", msgs, tmp_path, system_prompt="Return JSON only.", opener=fake_open)
    assert seen[0] == "http://localhost:8080/v1/chat/completions"
    assert "key=AIzaTestKey" in seen[1]
    ok, msg = check_llm_connection("google", tmp_path, opener=fake_open)
    assert ok and "CONNECTED (google" in msg
    with pytest.raises(ValueError):
        query_llm("unknown", msgs, tmp_path, opener=fake_open)


def test_query_llm_claude_cli_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    g_env = tmp_path / "global.env"
    monkeypatch.setattr("external_chat.llm_client.GLOBAL_ENV_PATH", g_env)
    monkeypatch.setattr("external_chat.llm_client.GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/claude" if name in ("claude", "claude.exe") else None)
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "stale-override-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    seen_envs: list[dict] = []

    def fake_run_env(cmd, **kwargs):
        seen_cmds.append(cmd)
        seen_envs.append(kwargs.get("env", {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run_env)
    ok, msg = check_llm_connection("claude-cli", tmp_path)
    assert ok and "CONNECTED (claude-cli / haiku (medium)): OK" in msg
    assert "--no-session-persistence" in seen_cmds[0] and "haiku" in seen_cmds[0] and "medium" in seen_cmds[0]
    assert "ANTHROPIC_API_KEY" not in seen_envs[0] and "ANTHROPIC_BASE_URL" not in seen_envs[0]
