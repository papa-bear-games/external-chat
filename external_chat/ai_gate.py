"""Deterministic JSON gatekeeper and executor for external AI chat actions."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from external_chat import APP_NAME, APP_VERSION
from external_chat.handoff import build_handoff, write_and_copy_handoff
from external_chat.llm_client import (
    CLAUDE_CLI_PRESETS,
    CLAUDE_EFFORT_PRESETS,
    GEMINI_KEY_URL,
    GEMINI_MODEL_PRESETS,
    check_llm_connection,
    load_env_config,
    query_llm,
    save_env_config,
    save_repo_ui_config,
)
from external_chat.slice import build_slice
from external_chat.web_chat import HALT_PREFIX, WEB_CHAT

WORKFLOW_DIR = Path(__file__).resolve().parent.parent
INPUT_PLACEHOLDER = "Paste ===ACTION=== packet or JSON here..."
OUTBOUND_CHAT_HEADER = "Gate result attached—please review and provide the next step:\n\n"


def format_clipboard_outbound(text: str) -> str:
    stripped = text.lstrip()
    if stripped.startswith(("# External Chat Assistant Rules", "Gate result attached")):
        return text
    return f"{OUTBOUND_CHAT_HEADER}{text}"


def summarize_work_progress(root: Path) -> tuple[int, int, str]:
    cw = Path(root).resolve() / ".hitch" / "CURRENT_WORK.md"
    if not cw.is_file():
        return 0, 0, ""
    done_n, total_n, next_task = 0, 0, ""
    for raw_ln in cw.read_text(encoding="utf-8", errors="ignore").splitlines():
        ln = raw_ln.strip()
        if ln.startswith(("- [x]", "- [X]", "* [x]", "* [X]")):
            done_n += 1
            total_n += 1
        elif ln.startswith(("- [ ]", "* [ ]")):
            total_n += 1
            if not next_task:
                next_task = ln[5:].strip()
    return done_n, total_n, next_task
FORBIDDEN_SEGMENTS = {".git"}
SECRET_PATTERNS = (
    re.compile(r"(^|/)\.env($|\.)", re.IGNORECASE),
    re.compile(r"\.(pem|key|pfx|p12)$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|credentials\.json|secrets?\.(json|ya?ml|toml))$", re.IGNORECASE),
)
PACKET_FILE_RE = re.compile(r"^(gate[_-].+|(slice|patch)[_-].+)\.json$", re.IGNORECASE)


def default_downloads_dir(cfg: dict[str, str] | None = None) -> Path:
    raw = (cfg or {}).get("AI_GATE_WATCH_DIR", "").strip()
    return Path(raw).expanduser().resolve() if raw else (Path.home() / "Downloads").resolve()


def _parse_dropped_file_candidate(raw: str) -> Path | None:
    first = raw.strip().strip("\x00").splitlines()[0].strip().strip('"') if raw.strip() else ""
    if first.lower().startswith("file://"):
        uri_path = urllib.parse.unquote(urllib.parse.urlparse(first).path)
        if os.name == "nt" and uri_path.startswith("/") and len(uri_path) > 2 and uri_path[2] == ":":
            uri_path = uri_path[1:]
        first = uri_path
    p = Path(first)
    return p.resolve() if first and p.suffix.lower() == ".json" and p.is_file() else None


def ingest_packet_file(file_path: Path, repo_root: Path, *, archive: bool = False) -> tuple[str, str]:
    p = Path(file_path)
    if not p.is_file() or p.stat().st_size == 0:
        return "skip", ""
    try:
        raw_text = p.read_text(encoding="utf-8-sig")
        obj = extract_json_object(raw_text)
    except Exception as exc:  # noqa: BLE001
        return "invalid", str(exc)
    target_repo = obj.get("repo")
    if isinstance(target_repo, str) and target_repo.strip() and target_repo.strip().lower() != repo_root.resolve().name.lower():
        return "mismatch", target_repo.strip()
    if archive and p.exists():
        proc_dir = repo_root.resolve() / ".hitch" / "processed_packets"
        proc_dir.mkdir(parents=True, exist_ok=True)
        dest = proc_dir / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{p.name}"
        try:
            shutil.move(str(p), str(dest))
        except OSError:
            p.unlink(missing_ok=True)
    return "ok", raw_text


def poll_downloads_folder(watch_dir: Path, repo_root: Path, seen_mtimes: dict[str, float]) -> tuple[str, str, Path | None]:
    if not watch_dir.is_dir():
        return "none", "", None
    cands = sorted([(e.stat().st_mtime, e) for e in watch_dir.iterdir() if e.is_file() and PACKET_FILE_RE.match(e.name) and e.stat().st_size > 0 and seen_mtimes.get(str(e.resolve())) != e.stat().st_mtime], reverse=True)
    for mtime, cand in cands:
        seen_mtimes[str(cand.resolve())] = mtime
        st, info = ingest_packet_file(cand, repo_root, archive=True)
        if st in ("ok", "mismatch"):
            return st, info, cand
    return "none", "", None


def build_audit_report(root: Path, *, run_pytest: bool = True) -> str:
    base = Path(root).resolve()
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    done_cnt, total_cnt, next_item = summarize_work_progress(base)
    git_stat = subprocess.run(["git", "status", "-sb"], cwd=base, capture_output=True, text=True, check=False).stdout.strip() or "(no git status)"
    git_log = subprocess.run(["git", "log", "-n", "10", "--oneline"], cwd=base, capture_output=True, text=True, check=False).stdout.strip() or "(no commits)"
    cw = base / ".hitch" / "CURRENT_WORK.md"
    cw_txt = cw.read_text(encoding="utf-8", errors="ignore").strip() if cw.is_file() else "(no .hitch/CURRENT_WORK.md)"
    if run_pytest:
        pt = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=base, capture_output=True, text=True, check=False)
        pt_out = ((pt.stdout or "") + "\n" + (pt.stderr or "")).strip() or f"exit={pt.returncode}"
    else:
        pt_out = "(pytest skipped)"
    err_log = base / ".hitch" / "gate_errors.log"
    err_tail = "\n".join(err_log.read_text(encoding="utf-8", errors="ignore").splitlines()[-20:]).strip() if err_log.is_file() else "(none)"
    return (
        f"# Progress & Audit Report: {base.name}\n"
        f"- **Generated:** {ts}\n"
        f"- **Checklist Progress:** {done_cnt}/{total_cnt} completed" + (f" (Next: {next_item})" if next_item else "") + "\n\n"
        f"## Git Status\n```text\n{git_stat}\n```\n\n"
        f"## Checklist (`.hitch/CURRENT_WORK.md`)\n```markdown\n{cw_txt}\n```\n\n"
        f"## Test Suite (`pytest -q`)\n```text\n{pt_out}\n```\n\n"
        f"## Last 10 Commits\n```text\n{git_log}\n```\n\n"
        f"## Recent Gate Errors (`.hitch/gate_errors.log` tail)\n```text\n{err_tail or '(none)'}\n```\n"
    )


class GateError(Exception):
    """Raised when incoming AI JSON fails schema, boundary, or execution checks."""


def copy_to_clipboard(text: str) -> None:
    subprocess.run(["clip.exe"], input=text.encode("utf-16le"), check=False)


def log_gate_error(root: Path, reason: str, *, details: str = "", step_id: str | None = None, raw_text: str = "") -> None:
    try:
        d = root.resolve() / ".hitch"
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        snippet = raw_text if len(raw_text) <= 4000 else raw_text[:4000] + "...[truncated]"
        lines = [f"=== [{ts}] step={step_id or 'UNKNOWN'} ===", f"ERROR: {reason}"]
        if details:
            lines.append(f"DETAILS: {details}")
        if snippet:
            lines.append(f"RAW:\n{snippet}")
        with (d / "gate_errors.log").open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n\n")
    except Exception:  # noqa: BLE001, S110
        pass


def format_error(reason: str, details: str = "", step_id: str | None = None, *, root: Path | None = None, raw_text: str = "") -> str:
    if root is not None:
        log_gate_error(root, reason, details=details, step_id=step_id, raw_text=raw_text)
    payload: dict[str, Any] = {}
    if step_id:
        payload["id"] = step_id
    payload["status"] = "REJECTED"
    payload["error"] = reason
    if details:
        payload["details"] = details
    return json.dumps(payload, indent=2)


def resolve_repo_path(raw_path: Any, root: Path, *, allow_missing: bool = False, allow_blueprint: bool = False) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise GateError(f"Invalid path value: {raw_path!r}")
    if raw_path.strip().startswith("@blueprint/"):
        if not allow_blueprint:
            raise GateError(f"Blueprint files are strictly read-only and cannot be patched: {raw_path}")
        link = root.resolve() / ".hitch" / "blueprint_link.json"
        if not link.is_file():
            raise GateError("Cannot resolve @blueprint/ path: missing .hitch/blueprint_link.json")
        try:
            bp_raw = json.loads(link.read_text(encoding="utf-8-sig")).get("blueprint_root", "")
        except Exception as exc:
            raise GateError(f"Invalid .hitch/blueprint_link.json: {exc}") from exc
        if not isinstance(bp_raw, str) or not bp_raw.strip():
            raise GateError("Missing 'blueprint_root' in .hitch/blueprint_link.json")
        bp_candidate = Path(bp_raw.strip())
        bp_root = (bp_candidate if bp_candidate.is_absolute() else (root.resolve() / bp_candidate)).resolve()
        rel_bp = raw_path.strip()[len("@blueprint/"):].lstrip("/\\")
        target = (bp_root / rel_bp).resolve()
        if not target.is_relative_to(bp_root) or target == bp_root:
            raise GateError(f"Path escapes blueprint root: {raw_path}")
        if not allow_missing and not target.is_file():
            raise GateError(f"Blueprint file does not exist: {raw_path}")
        return target
    norm = raw_path.strip().replace("\\", "/")
    if Path(norm).is_absolute() or re.match(r"^[A-Za-z]:", norm):
        raise GateError(f"Absolute paths are forbidden: {raw_path}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise GateError(f"Path traversal or empty target forbidden: {raw_path}")
    if any(p in FORBIDDEN_SEGMENTS for p in parts):
        raise GateError(f"Protected repository path forbidden: {raw_path}")
    if any(pat.search(norm) for pat in SECRET_PATTERNS):
        raise GateError(f"Sensitive/secret file path forbidden: {raw_path}")
    resolved_root = root.resolve()
    target = (resolved_root / norm).resolve()
    if not target.is_relative_to(resolved_root) or target == resolved_root:
        raise GateError(f"Path escapes repository root: {raw_path}")
    if not allow_missing and not target.is_file():
        raise GateError(f"Target file does not exist: {raw_path}")
    return target


def parse_sentinel_packet(raw_text: str) -> dict[str, Any]:
    lines = raw_text.splitlines()
    if "===END===" not in [ln.strip() for ln in lines]:
        raise GateError("Truncated sentinel packet: missing ===END=== marker.")
    data: dict[str, Any] = {}
    edits: list[dict[str, Any]] = []
    cur_edit: dict[str, Any] | None = None
    cur_key: str | None = None
    buf: list[str] = []

    def _flush() -> None:
        nonlocal cur_key, buf
        if not cur_key:
            return
        val = "\n".join(buf)
        if cur_edit is not None:
            if cur_key == "CREATE":
                cur_edit["create"] = val.strip().lower() in ("1", "true", "yes")
            elif cur_key in ("FILE", "OLD", "NEW"):
                cur_edit[cur_key.lower()] = val.strip() if cur_key == "FILE" else val
        elif cur_key == "FILES":
            data["files"] = [ln.strip() for ln in buf if ln.strip()]
        elif cur_key in ("ALLOW_WORKFLOW_EDIT", "SKIP_TEST_CHECK"):
            data[cur_key.lower()] = val.strip().lower() in ("1", "true", "yes")
        elif cur_key in ("ACTION", "ID", "REPO", "MESSAGE", "SUMMARY"):
            data[cur_key.lower()] = val.strip()
        cur_key, buf = None, []

    for ln in lines:
        s = ln.strip()
        if s == "===END===":
            _flush()
            break
        if s == "===EDIT===":
            _flush()
            if cur_edit is not None:
                edits.append(cur_edit)
            cur_edit = {"old": "", "new": ""}
            continue
        if s.startswith("===") and s.endswith("===") and len(s) > 6:
            _flush()
            cur_key = s[3:-3].strip().upper()
            continue
        if cur_key is not None:
            buf.append(ln)
    if cur_edit is not None:
        edits.append(cur_edit)
    if edits:
        data["edits"] = edits
    return data


def extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if not cleaned:
        raise GateError("Empty input: expected a JSON object or ===ACTION=== packet.")
    if "===ACTION===" in cleaned:
        return parse_sentinel_packet(cleaned[cleaned.find("===ACTION===") :])
    if cleaned.startswith("{"):
        try:
            direct = json.loads(cleaned)
            if isinstance(direct, dict):
                return direct
        except json.JSONDecodeError:
            pass
    fence = re.match(r"^```(?:json)?\s*\n([\s\(\S\)]*?)\n```$", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    tick3 = chr(96) * 3
    if not cleaned.startswith("{") and tick3 in cleaned:
        s_idx = cleaned.find(tick3)
        nl_idx = cleaned.find("\n", s_idx)
        e_idx = cleaned.rfind(tick3)
        if nl_idx != -1 and e_idx > nl_idx:
            cleaned = cleaned[nl_idx + 1 : e_idx].strip()
    if not cleaned.startswith("{") and "{" in cleaned and "}" in cleaned:
        cleaned = cleaned[cleaned.find("{") : cleaned.rfind("}") + 1]
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise GateError(f"Malformed JSON: {exc.msg} (line {exc.lineno}, col {exc.colno})") from exc
    if not isinstance(data, dict):
        raise GateError("Top-level JSON value must be an object.")
    return data


def validate_payload(data: dict[str, Any], root: Path) -> dict[str, Any]:
    action = data.get("action")
    if action not in ("slice", "patch", "done"):
        raise GateError("Field 'action' must be 'slice', 'patch', or 'done'.")
    step_id = data.get("id")
    if step_id is not None and (not isinstance(step_id, str) or not step_id.strip()):
        raise GateError("Field 'id' must be a non-empty string when provided.")
    clean_id = step_id.strip() if isinstance(step_id, str) else None
    target_repo = data.get("repo")
    if target_repo is not None:
        if not isinstance(target_repo, str) or not target_repo.strip():
            raise GateError("Field 'repo' must be a non-empty repository folder name when provided.")
        if target_repo.strip().lower() != root.resolve().name.lower():
            raise GateError(f"Repository mismatch: JSON targets '{target_repo.strip()}', but Gate is open in '{root.resolve().name}'.")
    if action == "slice":
        unknown = set(data.keys()) - {"id", "repo", "action", "files", "note"}
        if unknown:
            raise GateError(f"Unknown field(s) for slice action: {sorted(unknown)}")
        files = data.get("files")
        if not isinstance(files, list) or not files:
            raise GateError("Field 'files' must be a non-empty list of relative file paths.")
        validated = []
        for f in files:
            raw_f = f.strip() if isinstance(f, str) else ""
            base_f, span_f = (raw_f.rsplit(":", 1) if ":" in raw_f and "-" in raw_f.rsplit(":", 1)[1] else (raw_f, ""))
            if base_f.startswith("@blueprint/"):
                resolve_repo_path(base_f, root, allow_missing=False, allow_blueprint=True)
                validated.append(f"{base_f}:{span_f}" if span_f else base_f)
            else:
                rel_p = resolve_repo_path(base_f, root, allow_missing=True).relative_to(root.resolve()).as_posix()
                validated.append(f"{rel_p}:{span_f}" if span_f else rel_p)
        return {"id": clean_id, "action": "slice", "files": validated}
    if action == "done":
        unknown = set(data.keys()) - {"id", "repo", "action", "summary", "message"}
        if unknown:
            raise GateError(f"Unknown field(s) for done action: {sorted(unknown)}")
        summary = str(data.get("summary") or data.get("message") or "All tasks completed.").strip()
        return {"id": clean_id, "action": "done", "summary": summary}

    unknown = set(data.keys()) - {"id", "repo", "action", "message", "edits", "allow_workflow_edit", "skip_test_check"}
    if unknown:
        raise GateError(f"Unknown field(s) for patch action: {sorted(unknown)}")
    message = data.get("message")
    if not isinstance(message, str) or not message.strip():
        raise GateError("Field 'message' must be a non-empty commit message string.")
    edits = data.get("edits")
    if not isinstance(edits, list) or not edits:
        raise GateError("Field 'edits' must be a non-empty list of edit operations.")
    validated_edits: list[dict[str, Any]] = []
    for idx, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            raise GateError(f"Edit #{idx} must be an object.")
        if set(edit.keys()) - {"file", "old", "new", "create"}:
            raise GateError(f"Edit #{idx} has unknown field(s).")
        create = bool(edit.get("create", False))
        target = resolve_repo_path(edit.get("file"), root, allow_missing=create)
        old, new = edit.get("old", ""), edit.get("new")
        if not isinstance(old, str) or not isinstance(new, str):
            raise GateError(f"Edit #{idx} requires string 'old' and 'new' fields.")
        if not create and not old:
            raise GateError(f"Edit #{idx} requires non-empty 'old' text when create is false.")
        if create and target.exists():
            raise GateError(f"Edit #{idx} sets create=true but file already exists: {edit.get('file')}")
        validated_edits.append({
            "file": target.relative_to(root.resolve()).as_posix(),
            "target": target,
            "old": old,
            "new": new,
            "create": create,
        })
    skip_test_check = bool(data.get("skip_test_check", False))
    if not skip_test_check:
        touched = [e["file"] for e in validated_edits]
        touches_runtime_py = any(f.endswith(".py") and not f.startswith("tests/") for f in touched)
        touches_test_py = any(f.startswith("tests/") and Path(f).name.startswith("test_") and f.endswith(".py") for f in touched)
        if touches_runtime_py and not touches_test_py:
            raise GateError("Patch modifies runtime .py file(s) without adding/updating a tests/test_*.py file (set 'skip_test_check': true only for non-runtime refactors).")
    return {"id": clean_id, "action": "patch", "message": message.strip(), "edits": validated_edits, "allow_workflow_edit": bool(data.get("allow_workflow_edit", False))}


def _run_apply_patch(root: Path, message: str, allow_workflow_edit: bool) -> tuple[bool, str]:
    ps1 = WORKFLOW_DIR / "apply_patch.ps1"
    if not ps1.is_file():
        return False, f"apply_patch.ps1 not found at {ps1}"
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), "-Msg", message]
    if allow_workflow_edit:
        cmd.append("-AllowWorkflowEdit")
    res = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    return res.returncode == 0, (res.stdout + "\n" + res.stderr).strip()


def execute_gate(raw_text: str, root: Path | None = None, *, run_commit: bool = True) -> tuple[bool, str]:
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    step_id: str | None = None
    try:
        raw_obj = extract_json_object(raw_text)
        if isinstance(raw_obj.get("id"), str) and raw_obj["id"].strip():
            step_id = raw_obj["id"].strip()
        spec = validate_payload(raw_obj, base)
    except GateError as exc:
        return False, format_error(str(exc), step_id=step_id, root=base, raw_text=raw_text)
    except Exception as exc:  # noqa: BLE001
        return False, format_error(f"Unexpected gate error: {type(exc).__name__}: {exc}", step_id=step_id, root=base, raw_text=raw_text)
    if spec["action"] == "slice":
        sliced = build_slice(spec["files"], root=base)
        hdr = f"### [{step_id}] (repo: {base.name})" if step_id else f"### (repo: {base.name})"
        return True, f"{hdr}\n{sliced}"
    if spec["action"] == "done":
        done_cnt, total_cnt, next_item = summarize_work_progress(base)
        if total_cnt > 0 and done_cnt < total_cnt:
            return False, format_error(
                f"Cannot emit 'done': .hitch/CURRENT_WORK.md still has {total_cnt - done_cnt} unchecked item(s) (next: '{next_item}'). Complete all '[ ]' items first.",
                step_id=step_id,
                root=base,
                raw_text=raw_text,
            )
        prose_only = re.sub(r"===ACTION===.*?===END===", "", raw_text, flags=re.DOTALL).lower()
        open_markers = ("still open", "not yet implemented", "not implemented", "unfinished", "left to do", "remaining from stage")
        if any(m in prose_only for m in open_markers):
            return False, format_error(
                "Cannot emit 'done': your response indicates unfinished/open work remains. Add the remaining items as '[ ]' in .hitch/CURRENT_WORK.md and complete them first.",
                step_id=step_id,
                root=base,
                raw_text=raw_text,
            )
        done_obj: dict[str, Any] = {"repo": base.name}
        if step_id:
            done_obj["id"] = step_id
        done_obj.update({"status": "DONE", "summary": spec["summary"]})
        return True, json.dumps(done_obj, indent=2)

    snapshots: dict[Path, str | None] = {}
    try:
        for idx, op in enumerate(spec["edits"], start=1):
            t: Path = op["target"]
            if t not in snapshots:
                snapshots[t] = t.read_text(encoding="utf-8") if t.exists() else None
            if op["create"]:
                t.parent.mkdir(parents=True, exist_ok=True)
                t.write_text(op["new"], encoding="utf-8")
            else:
                cur = t.read_text(encoding="utf-8")
                if cur.count(op["old"]) != 1:
                    raise GateError(f"Edit #{idx} failed: expected exact 1 match in {op['file']}")
                t.write_text(cur.replace(op["old"], op["new"], 1), encoding="utf-8")
    except GateError as exc:
        for path, prev in snapshots.items():
            path.unlink() if prev is None and path.exists() else (path.write_text(prev, encoding="utf-8") if prev is not None else None)
        return False, format_error(str(exc), step_id=step_id)

    if run_commit:
        ok, out = _run_apply_patch(base, spec["message"], spec["allow_workflow_edit"])
        if not ok:
            for path, prev in snapshots.items():
                path.unlink() if prev is None and path.exists() else (path.write_text(prev, encoding="utf-8") if prev is not None else None)
            return False, format_error("apply_patch failed (changes rolled back)", out, step_id=step_id)
    receipt: dict[str, Any] = {"repo": base.name}
    if step_id:
        receipt["id"] = step_id
    receipt.update({"status": "APPLIED", "message": spec["message"], "files": [o["file"] for o in spec["edits"]]})
    return True, json.dumps(receipt, indent=2)


def _build_api_system_prompt(root: Path) -> str:
    rules_file = WORKFLOW_DIR / "external_chat" / "EXTERNAL_CHAT_MEMORY.md"
    rules = rules_file.read_text(encoding="utf-8").strip() if rules_file.is_file() else ""
    rname = root.resolve().name
    strict = (
        f"Active target repository name: '{rname}'. "
        "You are connected directly to the deterministic Gate executor in an autonomous loop. "
        "Inspect target files and plan/checklist files (.hitch/CURRENT_WORK.md, PLAN.md, or ROADMAP.md if requested) via 'slice' before patching. "
        "When executing a multi-step plan, apply one atomic 'patch' per turn. NEVER mark a '[ ]' item '[x]' in .hitch/CURRENT_WORK.md unless 100% of its requirements are implemented and verified—if a stage is only partially complete, break the remaining work into explicit '[ ]' sub-items instead. "
        "After receiving an APPLIED receipt, continue immediately to the next remaining item until every single '[ ]' item is 100% complete and verified, then emit 'done'. "
        "Respond with ONLY ONE ===ACTION=== packet (preferred) or ONE valid JSON object matching:\n"
        f'1) {{"id": "SLICE-01", "repo": "{rname}", "action": "slice", "files": ["path/to/file.py"]}}\n'
        f'2) {{"id": "PATCH-01", "repo": "{rname}", "action": "patch", "message": "[PATCH-01] summary", "edits": [{{"file": "path/to/file.py", "old": "exact", "new": "updated"}}]}}\n'
        f'3) {{"id": "DONE-01", "repo": "{rname}", "action": "done", "summary": "Completed all requested items."}}\n'
        "Do not include conversational prose outside the packet."
    )
    return f"{rules}\n\n{strict}".strip()


def run_api_turn(prompt_text: str, provider: str, history: list[dict[str, str]], root: Path, *, run_commit: bool = True, opener: Any = None, max_retries: int = 2) -> tuple[bool, str, str]:
    msg = prompt_text.strip()
    if not msg or msg == INPUT_PLACEHOLDER:
        return False, "", format_error("Empty API prompt: click 'Send Handoff' or type a goal first.")
    if not history and not msg.startswith("# External Chat Assistant Rules"):
        msg = f"{build_handoff(root)}\n\n## User Request\n{msg}"
    history.append({"role": "user", "content": msg})
    sys_prompt = _build_api_system_prompt(root)
    reply = ""
    out = ""
    for attempt in range(max_retries + 1):
        try:
            reply = query_llm(provider, history, root, system_prompt=sys_prompt, opener=opener)
        except Exception as exc:  # noqa: BLE001
            history.pop()
            return False, "", format_error(f"API request failed ({provider}): {type(exc).__name__}: {exc}", root=root)
        history.append({"role": "assistant", "content": reply})
        ok, out = execute_gate(reply, root=root, run_commit=run_commit)
        if ok or attempt >= max_retries:
            return ok, reply, out
        repair_msg = (
            f"Gate REJECTED your previous packet:\n{out}\n\n"
            "Fix the error (set ===CREATE=== true for new files, include a tests/test_*.py edit for runtime .py edits, or re-slice existing files) and resend ONE valid ===ACTION=== packet."
        )
        history.append({"role": "user", "content": repair_msg})
    return False, reply, out


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        res = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False)
        return str(pid) in res.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _kill_pid(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, check=False)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def acquire_repo_lock(repo_root: Path, *, replace_existing: bool = True) -> Path | None:
    digest = hashlib.sha256(str(repo_root.resolve()).lower().encode("utf-8")).hexdigest()[:16]
    lock_file = Path(tempfile.gettempdir()) / f"external_chat_gate_{digest}.lock"
    if lock_file.exists():
        raw = lock_file.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.isdigit() and _pid_alive(int(raw)):
            if not replace_existing:
                return None
            _kill_pid(int(raw))
    lock_file.write_text(str(os.getpid()), encoding="utf-8")
    return lock_file


def read_clipboard_file_text(tk_root: Any = None) -> str | None:
    if os.name == "nt":
        try:
            u32, s32 = ctypes.windll.user32, ctypes.windll.shell32
            if u32.IsClipboardFormatAvailable(15) and u32.OpenClipboard(0):
                try:
                    hdrop = u32.GetClipboardData(15)
                    if hdrop:
                        for idx in range(s32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)):
                            ln = s32.DragQueryFileW(hdrop, idx, None, 0)
                            buf = ctypes.create_unicode_buffer(ln + 1)
                            s32.DragQueryFileW(hdrop, idx, buf, ln + 1)
                            cand = Path(buf.value)
                            if cand.suffix.lower() == ".json" and cand.is_file():
                                return cand.read_text(encoding="utf-8-sig")
                finally:
                    u32.CloseClipboard()
        except Exception:  # noqa: BLE001, S110
            pass
    if tk_root is not None:
        for ctype in ("FILE_NAME", "text/uri-list"):
            try:
                cand = _parse_dropped_file_candidate(str(tk_root.clipboard_get(type=ctype)))
                if cand is not None:
                    return cand.read_text(encoding="utf-8-sig")
            except Exception:  # noqa: BLE001, S112
                continue
    return None


def _enable_win32_file_drop(tk_root: Any, on_files: Any) -> None:
    if os.name != "nt":
        return
    try:
        tk_root.update_idletasks()
        hwnd = int(tk_root.winfo_id())
        u32, s32 = ctypes.windll.user32, ctypes.windll.shell32
        s32.DragAcceptFiles(hwnd, True)
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
        get_wp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        set_wp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        get_wp.restype = set_wp.restype = ctypes.c_ssize_t
        orig = get_wp(hwnd, -4)
        def _proc(h: Any, msg: int, wp: int, lp: int) -> int:
            if msg == 0x0233:
                dropped = []
                for idx in range(s32.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)):
                    ln = s32.DragQueryFileW(wp, idx, None, 0)
                    buf = ctypes.create_unicode_buffer(ln + 1)
                    s32.DragQueryFileW(wp, idx, buf, ln + 1)
                    dropped.append(Path(buf.value))
                s32.DragFinish(wp)
                if dropped:
                    tk_root.after(0, lambda p=dropped: on_files(p))
                return 0
            return u32.CallWindowProcW(orig, h, msg, wp, lp)
        cb = WNDPROC(_proc)
        tk_root._win32_drop_cb = cb
        set_wp(hwnd, -4, ctypes.cast(cb, ctypes.c_void_p).value)
    except Exception:  # noqa: BLE001, S110
        pass


def run_gui_app(repo_root: Path, *, run_commit: bool = True) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    lock_file = acquire_repo_lock(repo_root)
    if lock_file is None:
        warn = tk.Tk()
        warn.withdraw()
        messagebox.showinfo("AI Gate Already Open", f"An AI Gate window is already open for:\n{repo_root}")
        warn.destroy()
        return 0

    last_out: dict[str, str] = {"text": ""}
    api_history: list[dict[str, str]] = []
    init_cfg = load_env_config(repo_root)
    root = tk.Tk()
    root.title(f"{APP_NAME} {APP_VERSION} - {repo_root.name} - {repo_root}")
    saved_geo = init_cfg.get("AI_GATE_GEOMETRY", "920x660").strip() or "920x660"
    root.geometry(saved_geo)
    root.minsize(680, 480)
    mode_var = tk.StringVar(value=init_cfg.get("AI_GATE_MODE", "Clipboard"))
    view_var = tk.StringVar(value=init_cfg.get("AI_GATE_VIEW", "Tabs"))
    auto_exec_var = tk.BooleanVar(value=init_cfg.get("AI_GATE_AUTO_EXEC", "1") == "1")
    watch_dl_var = tk.BooleanVar(value=init_cfg.get("AI_GATE_WATCH_DOWNLOADS", "1") == "1")
    prov_var = tk.StringVar(value=init_cfg.get("AI_GATE_PROVIDER", "local"))
    auto_loop_var = tk.BooleanVar(value=init_cfg.get("AI_GATE_AUTO_LOOP", "1") == "1")
    downloads_dir = default_downloads_dir(init_cfg)
    seen_downloads = {str(p.resolve()): p.stat().st_mtime for p in downloads_dir.iterdir() if p.is_file() and PACKET_FILE_RE.match(p.name)} if downloads_dir.is_dir() else {}
    mode_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_MODE": mode_var.get()}))
    view_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_VIEW": view_var.get()}))
    auto_exec_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_AUTO_EXEC": "1" if auto_exec_var.get() else "0"}))
    watch_dl_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_WATCH_DOWNLOADS": "1" if watch_dl_var.get() else "0"}))
    prov_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_PROVIDER": prov_var.get()}))
    auto_loop_var.trace_add("write", lambda *_: save_repo_ui_config(repo_root, {"AI_GATE_AUTO_LOOP": "1" if auto_loop_var.get() else "0"}))

    def open_env_modal() -> None:
        cfg = load_env_config(repo_root)
        dlg = tk.Toplevel(root)
        dlg.title("Setup")
        root.update_idletasks()
        dw, dh = 740, 480
        dx = max(0, root.winfo_x() + (root.winfo_width() - dw) // 2)
        dy = max(0, root.winfo_y() + (root.winfo_height() - dh) // 2)
        dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")
        dlg.minsize(680, 440)
        dlg.transient(root)
        dlg.grab_set()
        entries: dict[str, tk.Entry] = {}
        fields = [("GEMINI_API_KEY", True), ("GEMINI_MODEL", False), ("CLAUDE_CLI_MODEL", False), ("CLAUDE_CLI_EFFORT", False), ("LOCAL_LLM_BASE_URL", False), ("LOCAL_LLM_MODEL", False), ("LOCAL_LLM_API_KEY", True)]
        for r_idx, (key, secret) in enumerate(fields):
            tk.Label(dlg, text=key, font=("Segoe UI", 11, "bold")).grid(row=r_idx, column=0, sticky="w", padx=14, pady=6)
            ent = tk.Entry(dlg, width=34, font=("Consolas", 12), show="*" if secret else "")
            ent.insert(0, cfg.get(key, ""))
            ent.grid(row=r_idx, column=1, sticky="w", padx=8, pady=6)
            em = tk.Menu(dlg, tearoff=0, font=("Segoe UI", 10))
            em.add_command(label="Paste", command=lambda w=ent: (w.delete(0, "end"), w.insert(0, dlg.clipboard_get())))
            em.add_command(label="Copy", command=lambda w=ent: w.event_generate("<<Copy>>"))
            em.add_command(label="Clear", command=lambda w=ent: w.delete(0, "end"))
            ent.bind("<Button-3>", lambda e, m=em: m.tk_popup(e.x_root, e.y_root))
            entries[key] = ent
            if key == "GEMINI_API_KEY":
                tk.Button(dlg, text="Get Key", command=lambda: webbrowser.open(GEMINI_KEY_URL), fg="#1d4ed8", font=("Segoe UI", 9, "underline"), relief="flat", cursor="hand2").grid(row=r_idx, column=2, sticky="w", padx=4)
            elif key == "GEMINI_MODEL":
                pvar = tk.StringVar(value=cfg.get("GEMINI_MODEL", GEMINI_MODEL_PRESETS[0]))
                tk.OptionMenu(dlg, pvar, *GEMINI_MODEL_PRESETS, command=lambda v, e=ent: (e.delete(0, "end"), e.insert(0, v))).grid(row=r_idx, column=2, sticky="w", padx=4)
            elif key == "CLAUDE_CLI_MODEL":
                cvar = tk.StringVar(value=cfg.get("CLAUDE_CLI_MODEL", CLAUDE_CLI_PRESETS[0]))
                tk.OptionMenu(dlg, cvar, *CLAUDE_CLI_PRESETS, command=lambda v, e=ent: (e.delete(0, "end"), e.insert(0, v))).grid(row=r_idx, column=2, sticky="w", padx=4)
            elif key == "CLAUDE_CLI_EFFORT":
                evar = tk.StringVar(value=cfg.get("CLAUDE_CLI_EFFORT", CLAUDE_EFFORT_PRESETS[0]))
                tk.OptionMenu(dlg, evar, *CLAUDE_EFFORT_PRESETS, command=lambda v, e=ent: (e.delete(0, "end"), e.insert(0, v))).grid(row=r_idx, column=2, sticky="w", padx=4)

        dlg.columnconfigure(1, weight=1)
        m_status = tk.StringVar(value=f"Google AI Studio keys: {GEMINI_KEY_URL}")
        tk.Label(dlg, textvariable=m_status, fg="#0f172a", bg="#f8fafc", relief="solid", bd=1, font=("Consolas", 11), wraplength=680, justify="left", height=4, anchor="nw", padx=8, pady=6).grid(row=len(fields), column=0, columnspan=3, sticky="nsew", padx=14, pady=6)
        dlg.rowconfigure(len(fields), weight=1)

        def save_keys() -> None:
            save_env_config(repo_root, {k: e.get() for k, e in entries.items()})
            status_var.set("Saved global API config (~/.external_chat/global.env).")
            status_lbl.config(fg="#15803d")
            dlg.destroy()

        def probe_conn() -> None:
            test_btn.config(state="disabled", text="Testing...")
            save_env_config(repo_root, {k: e.get() for k, e in entries.items()})
            prov = prov_var.get()
            m_status.set(f"Testing {prov}...")
            def _run() -> None:
                ok_c, msg_c = check_llm_connection(prov, repo_root)
                short_c = msg_c if len(msg_c) <= 180 else msg_c[:177] + "..."
                def _finish() -> None:
                    if dlg.winfo_exists():
                        test_btn.config(state="normal", text="Test Connection")
                        m_status.set(short_c)
                    status_var.set("")
                    append_chat("GATE", msg_c, "ok" if ok_c else "err")
                root.after(0, _finish)
            threading.Thread(target=_run, daemon=True).start()

        b_row = tk.Frame(dlg)
        b_row.grid(row=len(fields) + 1, column=0, columnspan=3, sticky="e", padx=12, pady=10)
        test_btn = tk.Button(b_row, text="Test Connection", command=probe_conn, bg="#0f766e", fg="white", font=("Segoe UI", 11, "bold"), padx=14, pady=4)
        test_btn.pack(side="left", padx=8)
        tk.Button(b_row, text="Save", command=save_keys, bg="#1b7f3b", fg="white", font=("Segoe UI", 11, "bold"), padx=16, pady=4).pack(side="left")

    hdr = tk.Frame(root, bg="#1f242d", padx=14, pady=10)
    hdr.pack(fill="x")
    tk.Label(hdr, text=APP_NAME, fg="#ffffff", bg="#1f242d", font=("Segoe UI", 13, "bold")).pack(side="left")
    tk.Label(hdr, text="|", fg="#64748b", bg="#1f242d", font=("Segoe UI", 13, "bold")).pack(side="left", padx=8)
    tk.Label(hdr, text=APP_VERSION, fg="#93c5fd", bg="#1f242d", font=("Consolas", 11, "bold")).pack(side="left")
    hdr_r = tk.Frame(hdr, bg="#1f242d")
    hdr_r.pack(side="right")
    def restart_app() -> None:
        cmd = [sys.executable, "-m", "external_chat.ai_gate"] + ([] if run_commit else ["--no-commit"])
        on_close()
        subprocess.Popen(cmd, cwd=repo_root)

    def show_audit_report() -> None:
        status_var.set("Generating Audit Report (running pytest)...")
        status_lbl.config(fg="#1d4ed8")
        def _worker() -> None:
            rep = build_audit_report(repo_root, run_pytest=True)
            def _done() -> None:
                copy_to_clipboard(rep)
                status_var.set("Audit Report copied to clipboard!")
                status_lbl.config(fg="#15803d")
                pop = tk.Toplevel(root)
                pop.title(f"Progress & Audit Report — {repo_root.name}")
                pop.geometry("820x560")
                pop.transient(root)
                bar = tk.Frame(pop, padx=10, pady=8)
                bar.pack(side="bottom", fill="x")
                tk.Button(bar, text="Copy Report", command=lambda: copy_to_clipboard(rep), bg="#2563eb", fg="white", font=("Segoe UI", 10, "bold"), padx=12, pady=4).pack(side="left")
                tk.Button(bar, text="Close", command=pop.destroy, font=("Segoe UI", 10), padx=12, pady=4).pack(side="right")
                box = scrolledtext.ScrolledText(pop, wrap="word", font=("Consolas", 10), padx=10, pady=10)
                box.pack(fill="both", expand=True)
                box.insert("1.0", rep)
                box.config(state="disabled")
            root.after(0, _done)
        threading.Thread(target=_worker, daemon=True).start()

    tk.Label(hdr_r, text="View: ", fg="#9fb3c8", bg="#1f242d", font=("Segoe UI", 10, "bold")).pack(side="left")
    tk.OptionMenu(hdr_r, view_var, "Tabs", "Split", command=lambda _v: apply_view_layout()).pack(side="left", padx=(2, 10))
    tk.Button(hdr_r, text="Audit Report", command=show_audit_report, bg="#0f766e", fg="white", font=("Segoe UI", 10, "bold"), padx=10, pady=3).pack(side="left", padx=(0, 8))
    tk.Button(hdr_r, text="Restart", command=restart_app, bg="#475569", fg="white", font=("Segoe UI", 10, "bold"), padx=10, pady=3).pack(side="left", padx=(0, 8))
    tk.Button(hdr_r, text="Create & Copy Handoff", command=lambda: do_handoff(), bg="#2563eb", fg="white", font=("Segoe UI", 10, "bold"), padx=10, pady=3).pack(side="left")

    repo_banner = tk.Frame(root, bg="#e2e8f0", padx=14, pady=6)
    repo_banner.pack(fill="x")
    tk.Label(repo_banner, text=repo_root.name, fg="#0f172a", bg="#e2e8f0", font=("Segoe UI", 15, "bold"), anchor="center").pack(fill="x")
    tk.Label(repo_banner, text=str(repo_root), fg="#475569", bg="#e2e8f0", font=("Consolas", 9), anchor="center").pack(fill="x")

    tele_bar = tk.Frame(root, bg="#0f172a", padx=14, pady=5)
    tele_bar.pack(fill="x")
    spin_state: dict[str, Any] = {"active": False, "idx": 0}
    spin_frames = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
    spin_var = tk.StringVar(value="■")
    phase_var = tk.StringVar(value="IDLE — No active loop running")
    mile_var = tk.StringVar(value="")
    spin_lbl = tk.Label(tele_bar, textvariable=spin_var, fg="#94a3b8", bg="#0f172a", font=("Consolas", 13, "bold"), width=2)
    spin_lbl.pack(side="left")
    phase_lbl = tk.Label(tele_bar, textvariable=phase_var, fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 10, "bold"), anchor="w")
    phase_lbl.pack(side="left", padx=(4, 10))
    mile_lbl = tk.Label(tele_bar, textvariable=mile_var, fg="#93c5fd", bg="#0f172a", font=("Consolas", 10, "bold"), anchor="e", cursor="hand2")
    mile_lbl.pack(side="right")
    tip_win: dict[str, Any] = {"w": None, "full": ""}

    def _hide_tip(_e: object = None) -> None:
        if tip_win["w"] is not None and tip_win["w"].winfo_exists():
            tip_win["w"].destroy()
        tip_win["w"] = None

    def _show_tip(e: Any) -> None:
        _hide_tip()
        if not tip_win["full"]:
            return
        tw = tk.Toplevel(root)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{max(0, e.x_root - 260)}+{e.y_root + 16}")
        tk.Label(tw, text=tip_win["full"], bg="#1e293b", fg="#f8fafc", relief="solid", bd=1, padx=10, pady=6, font=("Consolas", 10), justify="left", wraplength=540).pack()
        tip_win["w"] = tw

    def _open_checklist_modal(_e: object = None) -> None:
        _hide_tip()
        cw = repo_root / ".hitch" / "CURRENT_WORK.md"
        body = cw.read_text(encoding="utf-8", errors="ignore").strip() if cw.is_file() else "No .hitch/CURRENT_WORK.md found in this repository."
        pop = tk.Toplevel(root)
        pop.title(f"Task Checklist — {repo_root.name}")
        pop.geometry("680x420")
        pop.transient(root)
        box = scrolledtext.ScrolledText(pop, wrap="word", font=("Consolas", 11), padx=10, pady=10)
        box.pack(fill="both", expand=True)
        box.insert("1.0", body)
        box.config(state="disabled")

    mile_lbl.bind("<Enter>", _show_tip)
    mile_lbl.bind("<Leave>", _hide_tip)
    mile_lbl.bind("<Button-1>", _open_checklist_modal)

    def refresh_milestones(loop_txt: str = "", patch_count: int = 0) -> None:
        done_n, total_n, nxt = summarize_work_progress(repo_root)
        tip_win["full"] = f"Next task: {nxt}\n(Click to view full .hitch/CURRENT_WORK.md checklist)" if nxt else "Click to view .hitch/CURRENT_WORK.md checklist"
        parts = [p for p in (loop_txt, f"Patches: {patch_count}" if patch_count else "", f"Tasks: {done_n}/{total_n}" if total_n else "") if p]
        if nxt:
            short_nxt = nxt if len(nxt) <= 38 else nxt[:35] + "..."
            parts.append(f"Next: {short_nxt}")
        mile_var.set(" | ".join(parts) if parts else "Tasks: none tracked")

    def _tick_spinner() -> None:
        if spin_state["active"] and root.winfo_exists():
            spin_var.set(spin_frames[spin_state["idx"] % len(spin_frames)])
            spin_state["idx"] += 1
            root.after(120, _tick_spinner)

    def set_telemetry(active: bool, phase: str, *, color: str = "#38bdf8", icon: str = "■", loop_txt: str = "", patch_count: int = 0) -> None:
        was_active = spin_state["active"]
        spin_state["active"] = active
        phase_var.set(phase)
        phase_lbl.config(fg=color)
        spin_lbl.config(fg=color)
        refresh_milestones(loop_txt=loop_txt, patch_count=patch_count)
        if active and not was_active:
            _tick_spinner()
        elif not active:
            spin_var.set(icon)

    refresh_milestones()

    sub_bar = tk.Frame(root, bg="#f8fafc", padx=14, pady=3)
    sub_bar.pack(fill="x")
    status_var = tk.StringVar(value="")
    status_lbl = tk.Label(sub_bar, textvariable=status_var, anchor="e", fg="#1f2937", bg="#f8fafc", font=("Segoe UI", 9, "bold"))
    status_lbl.pack(side="right")

    work_host = tk.Frame(root)
    work_host.pack(fill="both", expand=True, padx=14, pady=(2, 12))
    style = ttk.Style(root)
    style.configure("Gate.TNotebook.Tab", font=("Segoe UI", 10, "bold"), padding=(18, 6))
    notebook = ttk.Notebook(work_host, style="Gate.TNotebook")
    paned = tk.PanedWindow(work_host, orient="horizontal", sashwidth=6, bg="#cbd5e1", bd=0)

    def reset_in_box() -> None:
        in_box.delete("1.0", "end")
        in_box.insert("1.0", INPUT_PLACEHOLDER)

    clip_frame = tk.Frame(work_host)
    clip_split = tk.PanedWindow(clip_frame, orient="vertical", sashwidth=6, bg="#334155", bd=0)
    clip_split.pack(fill="both", expand=True, padx=14, pady=(6, 8))
    clip_top = tk.Frame(clip_frame)  # sibling of clip_split so it can sit in the split or stand alone above it
    clip_bot = tk.Frame(clip_split)
    clip_split.add(clip_bot, minsize=215, stretch="always")
    in_bar = tk.Frame(clip_top)
    in_bar.pack(side="bottom", fill="x", pady=(2, 6))
    in_box = scrolledtext.ScrolledText(clip_top, height=2, wrap="none", font=("Consolas", 12), undo=True)
    in_box.insert("1.0", INPUT_PLACEHOLDER)
    in_box.bind("<FocusIn>", lambda _e: in_box.delete("1.0", "end") if in_box.get("1.0", "end-1c") == INPUT_PLACEHOLDER else None)
    p_exec_btn = tk.Button(in_bar, text="Paste & Execute", width=15, command=lambda: paste_and_exec(), bg="#1b7f3b", activebackground="#15803d", fg="white", activeforeground="white", disabledforeground="#ffffff", font=("Segoe UI", 11, "bold"), padx=8, pady=4)
    paste_btn = tk.Button(in_bar, text="Paste", command=lambda: paste_clip(), font=("Segoe UI", 11), padx=12, pady=4)
    exec_btn = tk.Button(in_bar, text="Execute", command=lambda: do_exec(), bg="#1b7f3b", activebackground="#15803d", fg="white", activeforeground="white", disabledforeground="#ffffff", font=("Segoe UI", 11, "bold"), padx=14, pady=4)
    load_json_btn = tk.Button(in_bar, text="Load .json", command=lambda: load_json_dialog(), bg="#0f766e", fg="white", font=("Segoe UI", 10, "bold"), padx=10, pady=4)
    auto_exec_chk = tk.Checkbutton(in_bar, text="Auto-Execute", variable=auto_exec_var, command=lambda: sync_exec_buttons(), font=("Segoe UI", 10, "bold"))
    watch_dl_chk = tk.Checkbutton(in_bar, text="Watch Downloads", variable=watch_dl_var, font=("Segoe UI", 10, "bold"))

    clear_in_btn = tk.Button(in_bar, text="Clear Input", command=reset_in_box, font=("Segoe UI", 11), padx=12, pady=4)

    def sync_exec_buttons() -> None:
        for w in (p_exec_btn, paste_btn, exec_btn, load_json_btn, auto_exec_chk, watch_dl_chk, clear_in_btn, in_box):
            w.pack_forget()
        if auto_exec_var.get():
            # Input box hidden: only the button bar remains, above a full-height output pane.
            if str(clip_top) in map(str, clip_split.panes()):
                clip_split.forget(clip_top)
            clip_top.pack(before=clip_split, fill="x", padx=14, pady=(6, 0))
            if root.focus_get() == in_box:
                root.focus_set()
            p_exec_btn.pack(side="left", padx=(0, 6))
        else:
            clip_top.pack_forget()
            clip_split.add(clip_top, before=clip_bot, minsize=215, stretch="always")
            in_box.pack(side="top", fill="both", expand=True, pady=(0, 4))
            clear_in_btn.pack(side="right")
            paste_btn.pack(side="left", padx=(0, 6))
            exec_btn.pack(side="left", padx=(0, 6))
        load_json_btn.pack(side="left", padx=(0, 6))
        auto_exec_chk.pack(side="left", padx=(0, 4))
        watch_dl_chk.pack(side="left")

    sync_exec_buttons()

    def clear_stale(_e: object = None) -> None:
        if last_out["text"]:
            last_out["text"] = ""
            clip_status_var.set("")
            out_box.config(state="normal")
            out_box.delete("1.0", "end")
            out_box.insert("1.0", "This is where the output appears...")
            out_box.config(state="disabled")

    def load_packet_text(raw_payload: str, source_label: str) -> None:
        in_box.delete("1.0", "end")
        in_box.insert("1.0", raw_payload)
        clear_stale()
        if auto_exec_var.get():
            do_exec(override_raw=raw_payload, from_paste=True)
        else:
            status_var.set(f"Loaded {source_label} - click Execute.")
            status_lbl.config(fg="#1d4ed8")

    def load_json_file(file_path: Path, *, archive: bool = False) -> None:
        st, info = ingest_packet_file(file_path, repo_root, archive=archive)
        if st == "ok":
            load_packet_text(info, file_path.name)
        elif st == "mismatch":
            status_var.set(f"Ignored {file_path.name} (targets '{info}', active repo is '{repo_root.name}')")
            status_lbl.config(fg="#b45309")
        elif st == "invalid":
            status_var.set(f"Invalid JSON in {file_path.name}: {info}")
            status_lbl.config(fg="#b91c1c")

    def load_json_dialog() -> None:
        init_dir = str(downloads_dir) if downloads_dir.is_dir() else str(repo_root)
        chosen = filedialog.askopenfilename(parent=root, title="Select Gate JSON Packet", initialdir=init_dir, filetypes=[("JSON Packet", "*.json"), ("All Files", "*.*")])
        if chosen:
            load_json_file(Path(chosen), archive=False)

    def paste_clip(_e: object = None) -> str:
        file_txt = read_clipboard_file_text(root)
        if file_txt is not None:
            in_box.delete("1.0", "end")
            in_box.insert("1.0", file_txt)
            clear_stale()
            return "break"
        try:
            clip = root.clipboard_get()
            in_box.delete("1.0", "end")
            in_box.insert("1.0", clip)
            clear_stale()
        except tk.TclError:
            pass
        return "break"

    def paste_and_exec() -> None:
        in_box.delete("1.0", "end")  # never re-run leftover hidden text if the clipboard is empty
        paste_clip()
        do_exec(override_raw=in_box.get("1.0", "end-1c"))

    in_box.bind("<Key>", clear_stale)
    in_box.bind("<Control-v>", paste_clip)
    in_box.bind("<Control-V>", paste_clip)

    in_menu = tk.Menu(root, tearoff=0, font=("Segoe UI", 10))
    in_menu.add_command(label="Paste", command=paste_clip)
    in_menu.add_command(label="Copy", command=lambda: in_box.event_generate("<<Copy>>"))
    in_menu.add_command(label="Clear", command=reset_in_box)
    in_box.bind("<Button-3>", lambda e: in_menu.tk_popup(e.x_root, e.y_root))

    clip_status_var = tk.StringVar(value="")
    out_bar = tk.Frame(clip_bot)
    out_bar.pack(side="bottom", fill="x", pady=(2, 2))
    out_box = scrolledtext.ScrolledText(clip_bot, height=2, wrap="none", font=("Consolas", 12), bg="#f8fafc")
    out_box.pack(side="top", fill="both", expand=True, pady=(6, 4))
    out_box.insert("1.0", "This is where the output appears...")
    out_box.config(state="disabled")
    def _finish_copy() -> None:
        txt = last_out["text"] or out_box.get("1.0", "end-1c").strip()
        if txt and txt != "This is where the output appears...":
            clip_txt = format_clipboard_outbound(txt)
            root.clipboard_clear()
            root.clipboard_append(clip_txt)
            clip_status_var.set(f"Copied {len(clip_txt)} chars to clipboard.")
            clip_status_lbl.config(fg="#15803d")

    def on_copy_click() -> None:
        root.after(20, _finish_copy)

    copy_out_btn = tk.Button(out_bar, text="Copy Output", command=on_copy_click, bg="#facc15", activebackground="#eab308", fg="#0f172a", font=("Segoe UI", 11, "bold"), padx=14, pady=4)
    copy_out_btn.pack(side="left")
    clip_status_lbl = tk.Label(out_bar, textvariable=clip_status_var, anchor="w", fg="#1f2937", font=("Segoe UI", 10, "bold"), padx=12)
    clip_status_lbl.pack(side="left", fill="x", expand=True)

    api_frame = tk.Frame(work_host)
    api_bar = tk.Frame(api_frame, padx=12)
    api_bar.pack(fill="x", pady=(4, 4))
    tk.Label(api_bar, text="Provider:", font=("Segoe UI", 11, "bold")).pack(side="left")
    prov_menu = tk.OptionMenu(api_bar, prov_var, "local", "google", "google-web", "claude-cli")
    prov_menu.config(font=("Segoe UI", 10, "bold"), pady=3)
    prov_menu.pack(side="left", padx=(4, 6))
    tk.Button(api_bar, text="Setup", command=open_env_modal, bg="#334155", fg="white", font=("Segoe UI", 11, "bold"), padx=12, pady=4).pack(side="left", padx=(0, 6))
    stop_loop_evt = threading.Event()
    tk.Checkbutton(api_bar, text="Auto-Loop", variable=auto_loop_var, font=("Segoe UI", 10, "bold")).pack(side="left", padx=2)
    stop_loop_btn = tk.Button(api_bar, text="Stop", command=lambda: (stop_loop_evt.set(), status_var.set("Stopping Auto-Loop after current step...")), bg="#b91c1c", fg="white", disabledforeground="#ffffff", font=("Segoe UI", 10, "bold"), padx=10, pady=3, state="disabled")
    stop_loop_btn.pack(side="left", padx=(4, 2))
    tk.Button(api_bar, text="Start Google AI Mode", command=lambda: start_web_run(), bg="#1b7f3b", activebackground="#15803d", fg="white", activeforeground="white", font=("Segoe UI", 10, "bold"), padx=10, pady=3).pack(side="left", padx=(4, 2))
    tk.Button(api_bar, text="Reset", command=lambda: reset_chat(), font=("Segoe UI", 11), padx=10, pady=4).pack(side="right")

    api_split = tk.PanedWindow(api_frame, orient="vertical", sashwidth=6, bg="#334155", bd=0)
    api_split.pack(fill="both", expand=True, padx=12, pady=(0, 8))
    api_top = tk.Frame(api_split)
    api_bot = tk.Frame(api_split)
    api_split.add(api_top, minsize=215, stretch="always")
    api_split.add(api_bot, minsize=215, stretch="always")

    chat_box = scrolledtext.ScrolledText(api_top, height=2, wrap="word", font=("Consolas", 12), bg="#f8fafc")
    chat_box.pack(side="top", fill="both", expand=True, pady=(0, 6))

    chat_btn_bar = tk.Frame(api_bot)
    chat_btn_bar.pack(side="bottom", fill="x", pady=(2, 2))
    chat_input = scrolledtext.ScrolledText(api_bot, height=2, wrap="word", font=("Consolas", 12), undo=True)
    chat_input.pack(side="top", fill="both", expand=True, pady=(6, 4))
    def copy_all_chat() -> None:
        txt = chat_box.get("1.0", "end-1c").strip()
        if txt:
            root.clipboard_clear()
            root.clipboard_append(txt)
            status_var.set(f"Copied full transcript ({len(txt)} chars) to clipboard!")
            status_lbl.config(fg="#15803d")

    tk.Button(chat_btn_bar, text="Send (Ctrl+Enter)", command=lambda: send_chat_msg(), bg="#1b7f3b", fg="white", font=("Segoe UI", 11, "bold"), padx=12, pady=4).pack(side="left", padx=(0, 6))
    tk.Button(chat_btn_bar, text="Send Handoff", command=lambda: send_handoff_chat(), bg="#2563eb", fg="white", font=("Segoe UI", 11, "bold"), padx=12, pady=4).pack(side="left")
    tk.Button(chat_btn_bar, text="Clear Input", command=lambda: chat_input.delete("1.0", "end"), font=("Segoe UI", 11), padx=10, pady=4).pack(side="right")
    tk.Button(chat_btn_bar, text="Copy All", command=copy_all_chat, bg="#facc15", fg="#0f172a", font=("Segoe UI", 10, "bold"), padx=10, pady=4).pack(side="right", padx=(0, 6))
    for tag, col in (("you", "#1d4ed8"), ("ai", "#0f172a"), ("ok", "#15803d"), ("err", "#b91c1c")):
        chat_box.tag_config(tag, foreground=col, font=("Consolas", 12, "bold"))
    chat_box.insert("1.0", "Results ready. Click 'Setup' -> 'Test Connection', then type a goal or click 'Send Handoff'.\n", "ai")
    chat_box.config(state="disabled")
    chat_menu = tk.Menu(root, tearoff=0, font=("Segoe UI", 10))
    chat_menu.add_command(label="Paste", command=lambda: chat_input.insert("insert", root.clipboard_get()))
    chat_menu.add_command(label="Copy", command=lambda: chat_input.event_generate("<<Copy>>"))
    chat_menu.add_command(label="Clear", command=lambda: chat_input.delete("1.0", "end"))
    chat_input.bind("<Button-3>", lambda e: chat_menu.tk_popup(e.x_root, e.y_root))

    def switch_mode() -> None:
        if view_var.get() == "Split":
            return
        target_idx = 1 if mode_var.get() == "API" else 0
        if notebook.tabs() and notebook.index("current") != target_idx:
            notebook.select(target_idx)
        status_var.set("")
        if target_idx == 1:
            chat_input.focus_set()

    def _on_tab_changed(_e: object = None) -> None:
        if view_var.get() == "Split" or not notebook.tabs():
            return
        chosen = "API" if notebook.index("current") == 1 else "Clipboard"
        if mode_var.get() != chosen:
            mode_var.set(chosen)
        status_var.set("")
        if chosen == "API":
            chat_input.focus_set()

    def apply_view_layout() -> None:
        for tab_id in list(notebook.tabs()):
            notebook.forget(tab_id)
        for pane_id in list(paned.panes()):
            paned.forget(pane_id)
        notebook.pack_forget()
        paned.pack_forget()
        if view_var.get() == "Split":
            paned.pack(fill="both", expand=True)
            paned.add(clip_frame, minsize=300, stretch="always")
            paned.add(api_frame, minsize=300, stretch="always")
        else:
            notebook.pack(fill="both", expand=True)
            notebook.add(clip_frame, text="  Clipboard  ")
            notebook.add(api_frame, text="  API  ")
            switch_mode()

    notebook.bind("<<NotebookTabChanged>>", _on_tab_changed)
    apply_view_layout()

    def set_output(text: str, msg: str, color: str) -> None:
        last_out["text"] = text
        copy_to_clipboard(format_clipboard_outbound(text))
        clip_status_var.set(msg)
        clip_status_lbl.config(fg=color)
        out_box.config(state="normal")
        out_box.delete("1.0", "end")
        out_box.insert("1.0", text)
        out_box.config(state="disabled")

    def copy_out() -> None:
        if last_out["text"]:
            copy_to_clipboard(format_clipboard_outbound(last_out["text"]))
            clip_status_var.set("Output copied to clipboard!")
            clip_status_lbl.config(fg="#1d4ed8")

    def append_chat(role: str, text: str, tag: str = "ai") -> None:
        chat_box.config(state="normal")
        chat_box.insert("end", f"\n[{role}]\n", tag)
        chat_box.insert("end", text.strip() + "\n")
        chat_box.see("end")
        chat_box.config(state="disabled")

    def reset_chat() -> None:
        api_history.clear()
        chat_box.config(state="normal")
        chat_box.delete("1.0", "end")
        chat_box.insert("1.0", "Chat history cleared.\n", "ai")
        chat_box.config(state="disabled")
        status_var.set("API chat history cleared.")
        status_lbl.config(fg="#1d4ed8")

    def run_conn_check() -> None:
        prov = prov_var.get()
        status_var.set("")
        append_chat("GATE", f"Testing connection to {prov}...", "ai")
        def _w() -> None:
            ok_c, msg_c = check_llm_connection(prov, repo_root)
            root.after(0, lambda: append_chat("GATE", msg_c, "ok" if ok_c else "err"))
        threading.Thread(target=_w, daemon=True).start()

    def do_handoff() -> None:
        status_var.set("Building handoff snapshot...")
        status_lbl.config(fg="#1d4ed8")
        def _ho_worker() -> None:
            dest = write_and_copy_handoff(repo_root)
            text = dest.read_text(encoding="utf-8")
            def _ho_done() -> None:
                if mode_var.get() == "API":
                    send_handoff_chat(preloaded=text)
                else:
                    status_var.set("")
                    set_output(text, "HANDOFF COPIED - paste into chat!", "#1d4ed8")
            root.after(0, _ho_done)
        threading.Thread(target=_ho_worker, daemon=True).start()

    def send_handoff_chat(preloaded: str | None = None) -> None:
        api_history.clear()
        text = preloaded if preloaded is not None else write_and_copy_handoff(repo_root).read_text(encoding="utf-8")
        _dispatch_chat(text, label=f"Handoff snapshot ({len(text.splitlines())} lines)")

    def start_web_run() -> None:
        if str(stop_loop_btn.cget("state")) == "normal":
            status_var.set("A run is already in progress - press Stop first.")
            status_lbl.config(fg="#b45309")
            return
        goal = chat_input.get("1.0", "end-1c").strip()
        done_n, total_n, _nxt = summarize_work_progress(repo_root)
        mode_var.set("API")
        switch_mode()
        if not goal and done_n >= total_n:
            status_var.set("Nothing to work on: type a goal below, or add open items to .hitch/CURRENT_WORK.md.")
            status_lbl.config(fg="#b45309")
            return
        prov_var.set("google-web")
        auto_loop_var.set(True)
        text = write_and_copy_handoff(repo_root).read_text(encoding="utf-8")
        if goal:
            chat_input.delete("1.0", "end")
            text = f"{text}\n\n## User Request\n{goal}"
        send_handoff_chat(preloaded=text)

    def send_chat_msg() -> None:
        msg = chat_input.get("1.0", "end-1c").strip()
        if not msg:
            return
        chat_input.delete("1.0", "end")
        _dispatch_chat(msg, label=msg)

    def _dispatch_chat(prompt_payload: str, *, label: str) -> None:
        prov = prov_var.get()
        stop_loop_evt.clear()
        stop_loop_btn.config(state="normal")
        append_chat("YOU", label, "you")
        max_steps = 25 if auto_loop_var.get() else 1
        def worker() -> None:
            patches_applied, fail_streak = 0, 0
            try:
                cur_p = prompt_payload
                for step_num in range(1, max_steps + 1):
                    if stop_loop_evt.is_set():
                        root.after(0, lambda n=step_num, pc=patches_applied: (append_chat("GATE", "Auto-Loop stopped by user.", "err"), status_var.set("Auto-Loop stopped."), status_lbl.config(fg="#b45309"), set_telemetry(False, "STOPPED — Halted by user", color="#f59e0b", icon="■", loop_txt=f"Loop {n}/{max_steps}", patch_count=pc)))
                        break
                    root.after(0, lambda n=step_num, pc=patches_applied: (status_var.set(f"Auto-Loop Step {n}/{max_steps}: Waiting for {prov} API..."), status_lbl.config(fg="#1d4ed8"), set_telemetry(True, f"WORKING — Calling {prov} API (Step {n}/{max_steps})...", color="#38bdf8", loop_txt=f"Loop {n}/{max_steps}", patch_count=pc)))
                    turn_retries = 0 if auto_loop_var.get() else 2
                    ok, reply, out = run_api_turn(cur_p, prov, api_history, repo_root, run_commit=run_commit, max_retries=turn_retries)
                    is_done, is_applied = ok and '"status": "DONE"' in out, ok and '"status": "APPLIED"' in out
                    patches_applied += int(is_applied)
                    fail_streak = 0 if ok else (fail_streak + 1)
                    can_repair = (not ok) and fail_streak <= 3 and not (not reply and HALT_PREFIX in out)
                    will_cont = auto_loop_var.get() and (ok or can_repair) and not is_done and step_num < max_steps and not stop_loop_evt.is_set()
                    root.after(0, lambda r=reply, o=out, s=ok, n=step_num, pc=patches_applied, d=is_done, ap=is_applied, c=will_cont, fs=fail_streak: _render(r, o, s, prov, n, pc, d, ap, c, fs))
                    if not will_cont:
                        break
                    if ok:
                        cur_p = f"{out}\n\nContinue with the next remaining step, or emit action='done' if all requested work is complete."
                    elif reply:
                        cur_p = f"Gate REJECTED your previous packet (attempt {fail_streak}/3):\n{out}\n\nFix the error (set ===CREATE=== true for new files, add a tests/test_*.py edit for runtime .py edits, or re-slice existing files) and resend ONE valid ===ACTION=== packet."
                    else:
                        time.sleep(min(6, 2 * fail_streak))
                        cur_p = prompt_payload if not api_history else "Continue with the next remaining step, or emit action='done' if all requested work is complete."
            except Exception as exc:  # noqa: BLE001
                err = format_error(f"API worker error: {type(exc).__name__}: {exc}", root=repo_root)
                root.after(0, lambda o=err: _render("", o, False, prov, 1, 0, False, False, False, 0))
            finally:
                root.after(0, lambda: stop_loop_btn.config(state="disabled") if stop_loop_btn.winfo_exists() else None)
        def _render(reply: str, out: str, ok: bool, pname: str, step_num: int, pc: int, is_done: bool, is_applied: bool, will_cont: bool, fs: int) -> None:
            if reply:
                append_chat(f"AI ({pname}) [Step {step_num}]", reply, "ai")
            append_chat("GATE RESULT", out, "ok" if ok else "err")
            last_out["text"] = out
            copy_to_clipboard(out)
            ltxt = f"Loop {step_num}/{max_steps}"
            if is_done:
                status_var.set(f"AUTO-LOOP COMPLETE ({pname}) in {step_num} step(s)!")
                status_lbl.config(fg="#15803d")
                set_telemetry(False, f"COMPLETE — Finished in {step_num} step(s)", color="#4ade80", icon="✓", loop_txt=ltxt, patch_count=pc)
            elif will_cont and not ok:
                status_var.set(f"Step {step_num}: Gate rejected -> self-repairing ({fs}/3)...")
                status_lbl.config(fg="#b45309")
                set_telemetry(True, f"REPAIRING — Gate rejected, retrying ({fs}/3)...", color="#fbbf24", loop_txt=ltxt, patch_count=pc)
            elif will_cont:
                prog = f"Applied patch #{pc}" if is_applied else "Read slice"
                status_var.set(f"Step {step_num}: {prog} -> continuing Auto-Loop...")
                status_lbl.config(fg="#1d4ed8")
                set_telemetry(True, f"WORKING — {prog}, advancing to Step {step_num + 1}...", color="#38bdf8", loop_txt=ltxt, patch_count=pc)
            else:
                status_var.set(f"API OK ({pname}) - Gate executed!" if ok else f"API / GATE REJECTED ({pname})")
                status_lbl.config(fg="#15803d" if ok else "#b91c1c")
                set_telemetry(False, f"STOPPED — Completed {step_num} step(s)" if ok else "STOPPED — Gate rejected step", color="#4ade80" if ok else "#f87171", icon="✓" if ok else "✗", loop_txt=ltxt, patch_count=pc)
        threading.Thread(target=worker, daemon=True).start()

    def do_exec(_e: object = None, *, override_raw: str | None = None, from_paste: bool = False) -> str:
        if override_raw is None:
            if (view_var.get() == "Tabs" and mode_var.get() == "API") or (view_var.get() == "Split" and root.focus_get() == chat_input):
                send_chat_msg()
                return "break"
            if auto_exec_var.get():
                paste_and_exec()
                return "break"
        raw_in = override_raw if override_raw is not None else in_box.get("1.0", "end-1c")
        if raw_in.strip() == INPUT_PLACEHOLDER:
            raw_in = ""
        last_out["text"] = ""
        clip_status_var.set("Working...")
        clip_status_lbl.config(fg="#1d4ed8")
        out_box.config(state="normal")
        out_box.delete("1.0", "end")
        out_box.insert("1.0", "Working...")
        out_box.config(state="disabled")
        p_exec_btn.config(state="disabled", text="Working...")
        exec_btn.config(state="disabled")

        def _clip_worker() -> None:
            try:
                ok, out = execute_gate(raw_in, root=repo_root, run_commit=run_commit)
            except Exception as exc:  # noqa: BLE001
                ok, out = False, format_error(f"GUI execution error: {type(exc).__name__}: {exc}")
            root.after(0, lambda: _clip_done(ok, out))

        def _clip_done(ok: bool, out: str) -> None:
            p_exec_btn.config(state="normal", text="Paste & Execute")
            exec_btn.config(state="normal")
            if ok:
                reset_in_box()
                set_output(out, "OK - Result copied to clipboard!", "#15803d")
            else:
                if from_paste and raw_in:
                    in_box.delete("1.0", "end")
                    in_box.insert("1.0", raw_in)
                set_output(out, "REJECTED - Error copied to clipboard!", "#b91c1c")

        threading.Thread(target=_clip_worker, daemon=True).start()
        return "break"

    def on_close() -> None:
        try:
            geo = root.geometry()
            if geo and not geo.startswith("1x1"):
                save_repo_ui_config(repo_root, {"AI_GATE_GEOMETRY": geo})
        except Exception:  # noqa: BLE001, S110
            pass
        WEB_CHAT.close()
        if lock_file.exists():
            lock_file.unlink()
        root.destroy()

    def _on_dropped_files(paths: list[Path]) -> None:
        jfiles = [p for p in paths if p.suffix.lower() == ".json" and p.is_file()]
        if jfiles:
            load_json_file(jfiles[0], archive=False)

    def _poll_downloads_tick() -> None:
        try:
            if watch_dl_var.get():
                st, info, matched = poll_downloads_folder(downloads_dir, repo_root, seen_downloads)
                if st == "ok" and matched is not None:
                    load_packet_text(info, f"Downloads/{matched.name}")
                elif st == "mismatch" and matched is not None:
                    status_var.set(f"Downloads/{matched.name} targets '{info}' (active: '{repo_root.name}')")
                    status_lbl.config(fg="#b45309")
        except Exception:  # noqa: BLE001, S110
            pass
        if root.winfo_exists():
            root.after(1000, _poll_downloads_tick)

    _enable_win32_file_drop(root, _on_dropped_files)
    root.after(1000, _poll_downloads_tick)
    root.bind("<Control-Return>", do_exec)
    root.protocol("WM_DELETE_WINDOW", on_close)
    try:
        root.mainloop()
    finally:
        if lock_file.exists():
            lock_file.unlink()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Deterministic AI JSON gate for external-chat.")
    p.add_argument("--stdin", action="store_true")
    p.add_argument("--json", dest="json_text", default=None)
    p.add_argument("--no-commit", action="store_true")
    args = p.parse_args(argv)
    repo_root = Path.cwd().resolve()
    if args.json_text is None and not args.stdin:
        return run_gui_app(repo_root, run_commit=not args.no_commit)
    raw = args.json_text if args.json_text is not None else sys.stdin.read()
    ok, out = execute_gate(raw, root=repo_root, run_commit=not args.no_commit)
    copy_to_clipboard(out)
    print("GATE OK - copied to clipboard!" if ok else "GATE REJECTED - error copied to clipboard!", file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
