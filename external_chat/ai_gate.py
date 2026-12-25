"""Deterministic JSON gatekeeper and executor for external AI chat actions."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from external_chat.slice import build_slice

WORKFLOW_DIR = Path(__file__).resolve().parent.parent
FORBIDDEN_SEGMENTS = {".git"}
SECRET_PATTERNS = (
    re.compile(r"(^|/)\.env($|\.)", re.IGNORECASE),
    re.compile(r"\.(pem|key|pfx|p12)$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|credentials\.json|secrets?\.(json|ya?ml|toml))$", re.IGNORECASE),
)


class GateError(Exception):
    """Raised when incoming AI JSON fails schema, boundary, or execution checks."""


def copy_to_clipboard(text: str) -> None:
    subprocess.run(["clip.exe"], input=text.encode("utf-16le"), check=False)


def format_error(reason: str, details: str = "") -> str:
    payload: dict[str, Any] = {"status": "REJECTED", "error": reason}
    if details:
        payload["details"] = details
    return json.dumps(payload, indent=2)


def resolve_repo_path(raw_path: Any, root: Path, *, allow_missing: bool = False) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise GateError(f"Invalid path value: {raw_path!r}")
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


def extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if not cleaned:
        raise GateError("Empty input: expected a JSON object.")
    fence = re.match(r"^```(?:json)?\s*\n([\s\(\S\)]*?)\n```$", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise GateError(f"Malformed JSON: {exc.msg} (line {exc.lineno}, col {exc.colno})") from exc
    if not isinstance(data, dict):
        raise GateError("Top-level JSON value must be an object.")
    return data


def validate_payload(data: dict[str, Any], root: Path) -> dict[str, Any]:
    action = data.get("action")
    if action not in ("slice", "patch"):
        raise GateError("Field 'action' must be either 'slice' or 'patch'.")
    if action == "slice":
        unknown = set(data.keys()) - {"action", "files", "note"}
        if unknown:
            raise GateError(f"Unknown field(s) for slice action: {sorted(unknown)}")
        files = data.get("files")
        if not isinstance(files, list) or not files:
            raise GateError("Field 'files' must be a non-empty list of relative file paths.")
        validated = [resolve_repo_path(f, root, allow_missing=True).relative_to(root.resolve()).as_posix() for f in files]
        return {"action": "slice", "files": validated}

    unknown = set(data.keys()) - {"action", "message", "edits", "allow_workflow_edit"}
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
    return {"action": "patch", "message": message.strip(), "edits": validated_edits, "allow_workflow_edit": bool(data.get("allow_workflow_edit", False))}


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
    try:
        spec = validate_payload(extract_json_object(raw_text), base)
    except GateError as exc:
        return False, format_error(str(exc))
    if spec["action"] == "slice":
        return True, build_slice(spec["files"], root=base)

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
        return False, format_error(str(exc))

    if run_commit:
        ok, out = _run_apply_patch(base, spec["message"], spec["allow_workflow_edit"])
        if not ok:
            for path, prev in snapshots.items():
                path.unlink() if prev is None and path.exists() else (path.write_text(prev, encoding="utf-8") if prev is not None else None)
            return False, format_error("apply_patch failed (changes rolled back)", out)
    return True, json.dumps({"status": "APPLIED", "message": spec["message"], "files": [o["file"] for o in spec["edits"]]}, indent=2)


def prompt_gui_box(repo_name: str) -> str | None:
    import tkinter as tk
    from tkinter import scrolledtext
    submitted: dict[str, str | None] = {"text": None}
    root = tk.Tk()
    root.title(f"AI Gate - {repo_name}")
    root.geometry("760x500")
    tk.Label(root, text=f"Repo: {repo_name} | Paste strict JSON ('slice' or 'patch') and press Ctrl+Enter:", anchor="w", padx=10, pady=8).pack(fill="x")
    box = scrolledtext.ScrolledText(root, wrap="none", font=("Consolas", 10), undo=True)
    box.pack(fill="both", expand=True, padx=10, pady=(0, 8))
    box.focus_set()
    row = tk.Frame(root, padx=10, pady=8)
    row.pack(fill="x")
    def submit(_e: object = None) -> str:
        submitted["text"] = box.get("1.0", "end-1c")
        root.destroy()
        return "break"
    tk.Button(row, text="Execute & Copy Result (Ctrl+Enter)", command=submit, bg="#1b7f3b", fg="white", padx=12, pady=4).pack(side="right")
    tk.Button(row, text="Cancel", command=root.destroy, padx=10, pady=4).pack(side="right", padx=(0, 8))
    root.bind("<Control-Return>", submit)
    root.mainloop()
    return submitted["text"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Deterministic AI JSON gate for external-chat.")
    p.add_argument("--stdin", action="store_true")
    p.add_argument("--json", dest="json_text", default=None)
    p.add_argument("--no-commit", action="store_true")
    args = p.parse_args(argv)
    repo_root = Path.cwd().resolve()
    raw = args.json_text if args.json_text is not None else (sys.stdin.read() if args.stdin else prompt_gui_box(repo_root.name))
    if raw is None:
        return 0
    ok, out = execute_gate(raw, root=repo_root, run_commit=not args.no_commit)
    copy_to_clipboard(out)
    print("GATE OK - copied to clipboard!" if ok else "GATE REJECTED - error copied to clipboard!", file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
