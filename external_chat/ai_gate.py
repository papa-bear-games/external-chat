"""Deterministic JSON gatekeeper and executor for external AI chat actions."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from external_chat.handoff import write_and_copy_handoff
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


def format_error(reason: str, details: str = "", step_id: str | None = None) -> str:
    payload: dict[str, Any] = {}
    if step_id:
        payload["id"] = step_id
    payload["status"] = "REJECTED"
    payload["error"] = reason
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
    step_id = data.get("id")
    if step_id is not None and (not isinstance(step_id, str) or not step_id.strip()):
        raise GateError("Field 'id' must be a non-empty string when provided.")
    clean_id = step_id.strip() if isinstance(step_id, str) else None
    if action == "slice":
        unknown = set(data.keys()) - {"id", "action", "files", "note"}
        if unknown:
            raise GateError(f"Unknown field(s) for slice action: {sorted(unknown)}")
        files = data.get("files")
        if not isinstance(files, list) or not files:
            raise GateError("Field 'files' must be a non-empty list of relative file paths.")
        validated = [resolve_repo_path(f, root, allow_missing=True).relative_to(root.resolve()).as_posix() for f in files]
        return {"id": clean_id, "action": "slice", "files": validated}

    unknown = set(data.keys()) - {"id", "action", "message", "edits", "allow_workflow_edit"}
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
        return False, format_error(str(exc), step_id=step_id)
    if spec["action"] == "slice":
        sliced = build_slice(spec["files"], root=base)
        return True, (f"### [{step_id}]\n{sliced}" if step_id else sliced)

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
    receipt: dict[str, Any] = {}
    if step_id:
        receipt["id"] = step_id
    receipt.update({"status": "APPLIED", "message": spec["message"], "files": [o["file"] for o in spec["edits"]]})
    return True, json.dumps(receipt, indent=2)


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


def acquire_repo_lock(repo_root: Path) -> Path | None:
    digest = hashlib.sha256(str(repo_root.resolve()).lower().encode("utf-8")).hexdigest()[:16]
    lock_file = Path(tempfile.gettempdir()) / f"external_chat_gate_{digest}.lock"
    if lock_file.exists():
        raw = lock_file.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.isdigit() and _pid_alive(int(raw)):
            return None
    lock_file.write_text(str(os.getpid()), encoding="utf-8")
    return lock_file


def run_gui_app(repo_root: Path, *, run_commit: bool = True) -> int:
    import tkinter as tk
    from tkinter import messagebox, scrolledtext

    lock_file = acquire_repo_lock(repo_root)
    if lock_file is None:
        warn = tk.Tk()
        warn.withdraw()
        messagebox.showinfo("AI Gate Already Open", f"An AI Gate window is already open for:\n{repo_root}")
        warn.destroy()
        return 0

    last_out: dict[str, str] = {"text": ""}
    root = tk.Tk()
    root.title(f"AI Gate - {repo_root.name} - {repo_root}")
    root.geometry("860x640")
    root.minsize(640, 460)

    hdr = tk.Frame(root, bg="#1f242d", padx=14, pady=10)
    hdr.pack(fill="x")
    hdr_c = tk.Frame(hdr, bg="#1f242d")
    hdr_c.pack(anchor="center")
    tk.Label(hdr_c, text=f"REPO: {repo_root.name}", fg="#ffffff", bg="#1f242d", font=("Segoe UI", 12, "bold")).pack(side="left")
    tk.Label(hdr_c, text=f"  |  {repo_root}  ", fg="#9fb3c8", bg="#1f242d", font=("Consolas", 11)).pack(side="left")
    tk.Button(hdr_c, text="Create & Copy Handoff", command=lambda: do_handoff(), bg="#2563eb", fg="white", font=("Segoe UI", 11, "bold"), padx=14, pady=4).pack(side="left", padx=6)

    in_bar = tk.Frame(root, padx=14)
    in_bar.pack(fill="x", pady=(10, 4))
    in_c = tk.Frame(in_bar)
    in_c.pack(anchor="center")
    tk.Label(in_c, text="1. Input: ", font=("Segoe UI", 11, "bold")).pack(side="left")
    tk.Button(in_c, text="Paste JSON", command=lambda: paste_clip(), font=("Segoe UI", 11, "bold"), padx=14, pady=4).pack(side="left", padx=4)
    tk.Button(in_c, text="Execute (Ctrl+Enter)", command=lambda: do_exec(), bg="#1b7f3b", fg="white", font=("Segoe UI", 11, "bold"), padx=14, pady=4).pack(side="left", padx=4)
    tk.Button(in_c, text="Clear Input", command=lambda: in_box.delete("1.0", "end"), font=("Segoe UI", 11), padx=14, pady=4).pack(side="left", padx=4)

    in_box = scrolledtext.ScrolledText(root, height=11, wrap="none", font=("Consolas", 12), undo=True)
    in_box.pack(fill="both", expand=True, padx=14, pady=(0, 8))
    in_box.insert("1.0", "This is where the JSON input goes...")
    in_box.bind("<FocusIn>", lambda _e: in_box.delete("1.0", "end") if in_box.get("1.0", "end-1c") == "This is where the JSON input goes..." else None)

    def clear_stale(_e: object = None) -> None:
        if last_out["text"]:
            last_out["text"] = ""
            status_var.set("Ready to execute.")
            status_lbl.config(fg="#374151")
            out_box.config(state="normal")
            out_box.delete("1.0", "end")
            out_box.insert("1.0", "This is where the output appears...")
            out_box.config(state="disabled")

    def paste_clip(_e: object = None) -> str:
        try:
            clip = root.clipboard_get()
            in_box.delete("1.0", "end")
            in_box.insert("1.0", clip)
            clear_stale()
        except tk.TclError:
            pass
        return "break"

    in_box.bind("<Key>", clear_stale)
    in_box.bind("<Control-v>", paste_clip)
    in_box.bind("<Control-V>", paste_clip)

    in_menu = tk.Menu(root, tearoff=0, font=("Segoe UI", 10))
    in_menu.add_command(label="Paste", command=paste_clip)
    in_menu.add_command(label="Copy", command=lambda: in_box.event_generate("<<Copy>>"))
    in_menu.add_command(label="Clear", command=lambda: in_box.delete("1.0", "end"))
    in_box.bind("<Button-3>", lambda e: in_menu.tk_popup(e.x_root, e.y_root))

    tk.Frame(root, height=4, bg="#334155").pack(fill="x", padx=14, pady=4)

    status_var = tk.StringVar(value="Ready - click 'Create & Copy Handoff' or paste JSON above.")
    status_lbl = tk.Label(root, textvariable=status_var, anchor="center", fg="#1f2937", font=("Segoe UI", 11, "bold"))
    status_lbl.pack(fill="x", padx=14)

    out_bar = tk.Frame(root, padx=14)
    out_bar.pack(fill="x", pady=4)
    out_c = tk.Frame(out_bar)
    out_c.pack(anchor="center")
    tk.Label(out_c, text="2. Output: ", font=("Segoe UI", 11, "bold")).pack(side="left")
    tk.Button(out_c, text="Copy Output", command=lambda: copy_out(), font=("Segoe UI", 11, "bold"), padx=14, pady=4).pack(side="left", padx=4)

    out_box = scrolledtext.ScrolledText(root, height=12, wrap="none", font=("Consolas", 12), bg="#f8fafc")
    out_box.pack(fill="both", expand=True, padx=14, pady=(0, 12))
    out_box.insert("1.0", "This is where the output appears...")
    out_box.config(state="disabled")

    def set_output(text: str, msg: str, color: str) -> None:
        last_out["text"] = text
        copy_to_clipboard(text)
        status_var.set(msg)
        status_lbl.config(fg=color)
        out_box.config(state="normal")
        out_box.delete("1.0", "end")
        out_box.insert("1.0", text)
        out_box.config(state="disabled")

    def copy_out() -> None:
        if last_out["text"]:
            copy_to_clipboard(last_out["text"])
            status_var.set("Output copied to clipboard!")
            status_lbl.config(fg="#1d4ed8")

    def do_handoff() -> None:
        dest = write_and_copy_handoff(repo_root)
        set_output(dest.read_text(encoding="utf-8"), "HANDOFF COPIED - paste into chat!", "#1d4ed8")

    def do_exec(_e: object = None) -> str:
        ok, out = execute_gate(in_box.get("1.0", "end-1c"), root=repo_root, run_commit=run_commit)
        if ok:
            in_box.delete("1.0", "end")
            set_output(out, "OK - Result copied to clipboard! (Input cleared)", "#15803d")
        else:
            set_output(out, out.splitlines()[0] if "REJECTED" in out else "REJECTED - Error copied!", "#b91c1c")
        return "break"

    def on_close() -> None:
        if lock_file.exists():
            lock_file.unlink()
        root.destroy()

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
