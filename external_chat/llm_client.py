"""Pure-stdlib LLM client for Local OpenAI-compatible and Google AI Studio APIs."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

WORKFLOW_ROOT = Path(__file__).resolve().parent.parent
GLOBAL_CONFIG_DIR = Path.home() / ".external_chat"
GLOBAL_ENV_PATH = GLOBAL_CONFIG_DIR / "global.env"
GEMINI_HOST = "generativelanguage." + "googleapis.com"
GEMINI_KEY_URL = "https://google.com"
GEMINI_MODEL_PRESETS = (
    "gemma-4-31b-it",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
)
CLAUDE_CLI_PRESETS = ("haiku", "sonnet", "opus")
CLAUDE_EFFORT_PRESETS = ("medium", "low", "high")
DEFAULT_ENV = {
    "AI_GATE_MODE": "Clipboard",
    "AI_GATE_VIEW": "Tabs",
    "AI_GATE_AUTO_EXEC": "1",
    "AI_GATE_PROVIDER": "local",
    "AI_GATE_GEOMETRY": "920x660",
    "LOCAL_LLM_BASE_URL": "http://localhost:8080/v1",
    "LOCAL_LLM_MODEL": "default",
    "LOCAL_LLM_API_KEY": "",
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": GEMINI_MODEL_PRESETS[0],
    "CLAUDE_CLI_MODEL": CLAUDE_CLI_PRESETS[0],
    "CLAUDE_CLI_EFFORT": CLAUDE_EFFORT_PRESETS[0],
}


def ensure_env_gitignored(root: Path) -> None:
    gi = root / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    changed = False
    for entry in (".env", ".env.*"):
        if entry not in [ln.strip() for ln in lines]:
            lines.append(entry)
            changed = True
    if changed:
        gi.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_env_file(env_path: Path, cfg: dict[str, str]) -> None:
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, val = line.split("=", 1)
        if k.strip():
            cfg[k.strip()] = val.strip().strip('"').strip("'")


def _resolve_global_env(app_env: Path | None = None) -> Path:
    if app_env is not None:
        return app_env
    if not GLOBAL_ENV_PATH.is_file():
        legacy = WORKFLOW_ROOT / ".env"
        if legacy.is_file():
            GLOBAL_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            GLOBAL_ENV_PATH.write_text(legacy.read_text(encoding="utf-8-sig"), encoding="utf-8")
    return GLOBAL_ENV_PATH


UI_STATE_KEYS = (
    "AI_GATE_MODE",
    "AI_GATE_VIEW",
    "AI_GATE_AUTO_EXEC",
    "AI_GATE_WATCH_DOWNLOADS",
    "AI_GATE_PROVIDER",
    "AI_GATE_AUTO_LOOP",
    "AI_GATE_GEOMETRY",
)


def load_repo_ui_config(root: Path) -> dict[str, str]:
    ui_path = Path(root).resolve() / ".hitch" / "gate_ui.json"
    if not ui_path.is_file():
        return {}
    try:
        raw = json.loads(ui_path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}
    return {k: str(v) for k, v in raw.items() if k in UI_STATE_KEYS and v is not None} if isinstance(raw, dict) else {}


def save_repo_ui_config(root: Path, updates: dict[str, str]) -> Path:
    ui_path = Path(root).resolve() / ".hitch" / "gate_ui.json"
    ui_path.parent.mkdir(parents=True, exist_ok=True)
    cur = load_repo_ui_config(root)
    for k, v in updates.items():
        if k in UI_STATE_KEYS:
            cur[k] = str(v).strip()
    ui_path.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    return ui_path


def load_env_config(root: Path, *, app_env: Path | None = None) -> dict[str, str]:
    target_env = _resolve_global_env(app_env)
    cfg = dict(DEFAULT_ENV)
    _read_env_file(target_env, cfg)
    cfg.update(load_repo_ui_config(root))
    return cfg


def save_env_config(root: Path, updates: dict[str, str], *, sync_global: bool = True, app_env: Path | None = None) -> Path:
    target_env = _resolve_global_env(app_env)
    target_env.parent.mkdir(parents=True, exist_ok=True)
    ensure_env_gitignored(target_env.parent)
    merged = load_env_config(root, app_env=target_env)
    for k, v in updates.items():
        merged[k.strip()] = v.strip()
    payload = "\n".join(f"{k}={v}" for k, v in merged.items()) + "\n"
    target_env.write_text(payload, encoding="utf-8")
    return target_env


def check_llm_connection(provider: str, root: Path, *, opener: Callable | None = None) -> tuple[bool, str]:
    cfg = load_env_config(root)
    prov = provider.strip().lower()
    if prov == "google-web":
        if importlib.util.find_spec("playwright") is None:
            return False, "FAILED (google-web): Playwright is not installed. Run: python -m pip install playwright"
        return True, "READY (google-web): Playwright is installed. The browser opens when a run starts."
    if prov == "google":
        model = cfg.get("GEMINI_MODEL", DEFAULT_ENV["GEMINI_MODEL"])
    elif prov == "claude-cli":
        model = f"{cfg.get('CLAUDE_CLI_MODEL', DEFAULT_ENV['CLAUDE_CLI_MODEL'])} ({cfg.get('CLAUDE_CLI_EFFORT', DEFAULT_ENV['CLAUDE_CLI_EFFORT'])})"
    else:
        model = cfg.get("LOCAL_LLM_MODEL", DEFAULT_ENV["LOCAL_LLM_MODEL"])
    try:
        reply = query_llm(prov, [{"role": "user", "content": "Reply with exactly: OK"}], root, opener=opener, timeout=25)
        return True, f"CONNECTED ({prov} / {model}): {reply.strip()[:80]}"
    except Exception as exc:  # noqa: BLE001
        return False, f"FAILED ({prov} / {model}): {type(exc).__name__}: {exc}"


def _send_json(req: urllib.request.Request, send: Callable) -> dict:
    try:
        with send(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"HTTP {exc.code} {exc.reason}: {err_body[:400]}") from exc


def query_llm(provider: str, messages: list[dict[str, str]], root: Path, *, system_prompt: str = "", opener: Callable | None = None, timeout: int = 180) -> str:
    cfg = load_env_config(root)
    send = opener or urllib.request.urlopen
    prov = provider.strip().lower()
    if prov == "local":
        base = cfg.get("LOCAL_LLM_BASE_URL", DEFAULT_ENV["LOCAL_LLM_BASE_URL"]).rstrip("/")
        if not base.endswith("/v1"):
            base = f"{base}/v1"
        headers = {"Content-Type": "application/json"}
        if cfg.get("LOCAL_LLM_API_KEY"):
            headers["Authorization"] = f"Bearer {cfg['LOCAL_LLM_API_KEY']}"
        api_msgs = ([{"role": "system", "content": system_prompt}] if system_prompt.strip() else []) + list(messages)
        body = json.dumps({"model": cfg.get("LOCAL_LLM_MODEL", "default"), "messages": api_msgs, "temperature": 0.1}).encode("utf-8")
        req = urllib.request.Request(f"{base}/chat/completions", data=body, headers=headers, method="POST")
        data = _send_json(req, send)
        return data["choices"][0]["message"]["content"]
    if prov == "google":
        api_key = cfg.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise ValueError("GEMINI_API_KEY is missing in .env")
        model = cfg.get("GEMINI_MODEL", DEFAULT_ENV["GEMINI_MODEL"]).strip()
        url = f"https://{GEMINI_HOST}/v1beta/models/{model}:generateContent?key={api_key}"
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]} for m in messages]
        payload: dict = {"contents": contents, "generationConfig": {"temperature": 0.1}}
        if system_prompt.strip():
            payload["systemInstruction"] = {"parts": [{"text": system_prompt.strip()}]}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        data = _send_json(req, send)
        return data["candidates"][0]["content"]["parts"][0]["text"]
    if prov == "google-web":
        from external_chat.web_chat import WEB_CHAT
        return WEB_CHAT.ask(list(messages), system_prompt, cfg)
    if prov == "claude-cli":
        exe = (shutil.which("claude.exe") if os.name == "nt" else None) or shutil.which("claude")
        if not exe:
            raise FileNotFoundError("Claude CLI ('claude') was not found on PATH.")
        model = cfg.get("CLAUDE_CLI_MODEL", DEFAULT_ENV["CLAUDE_CLI_MODEL"]).strip() or "haiku"
        effort = cfg.get("CLAUDE_CLI_EFFORT", DEFAULT_ENV["CLAUDE_CLI_EFFORT"]).strip() or "medium"
        transcript = "\n\n".join(f"{m['role'].upper()}:\n{m['content']}" for m in messages)
        low_exe = exe.lower()
        if os.name == "nt" and low_exe.endswith(".ps1"):
            prefix = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", exe]
        elif os.name == "nt" and low_exe.endswith((".cmd", ".bat")):
            prefix = ["cmd.exe", "/d", "/c", exe]
        else:
            prefix = [exe]
        cmd = [*prefix, "-p", "--output-format", "text", "--no-session-persistence", "--model", model, "--effort", effort, "--permission-mode", "plan"]
        if system_prompt.strip():
            cmd.extend(["--system-prompt", system_prompt.strip()])
        blocked = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "CLAUDE_API_KEY"}
        clean_env = {k: v for k, v in os.environ.items() if k not in blocked}
        kw: dict = {"cwd": root, "env": clean_env, "capture_output": True, "text": True, "encoding": "utf-8", "timeout": timeout, "check": False}
        if len(transcript) < 6000:
            cmd.append(transcript)
            kw["stdin"] = subprocess.DEVNULL
        else:
            kw["input"] = transcript
        if os.name == "nt":
            kw["creationflags"] = 0x08000000
        res = subprocess.run(cmd, **kw)
        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
            raise RuntimeError(f"Claude CLI failed: {err_msg[:400]}")
        return res.stdout.strip()
    raise ValueError(f"Unsupported API provider: {provider}")
