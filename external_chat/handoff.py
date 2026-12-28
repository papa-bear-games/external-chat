"""Compact (~65-line cap) handoff snapshot generator for external AI chats."""
import subprocess
from pathlib import Path

from external_chat.repo_map import build_repo_map
from external_chat.slice import _resolve_blueprint_root
from external_chat.sync import MASTER_FILE, sync_memory

MAX_HANDOFF_LINES = 145


def _sh(cmd: list[str], cwd: Path) -> str:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    return res.stdout.strip()


def _active_goal(root: Path) -> str:
    sections: list[str] = []
    bp_link = root / ".hitch" / "blueprint_link.json"
    if bp_link.is_file():
        sections.append(f"- Linked Blueprint Repo: `{bp_link.read_text(encoding='utf-8').strip()}` (use `@blueprint/...` in `slice` to inspect specs read-only)")
    bp_prog = root / ".hitch" / "BUILD_PROGRESS.md"
    if bp_prog.is_file():
        unchecked = [ln.strip() for ln in bp_prog.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip().startswith("- [ ]")]
        if unchecked:
            sections.append(f"- Next Blueprint Stage: {unchecked[0]}")
    cw = root / ".hitch" / "CURRENT_WORK.md"
    if cw.is_file():
        body = cw.read_text(encoding="utf-8", errors="ignore").strip()
        if body:
            sections.append(body)
    if sections:
        return "\n".join(sections)
    return "- (No active CURRENT_WORK.md; ask user whether to work off PLAN.md, ROADMAP.md, or start a new task)"


def build_handoff(root: Path | None = None, max_lines: int = MAX_HANDOFF_LINES) -> str:
    """Build a compact handoff markdown block capped at max_lines."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    branch = _sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], base) or "unknown"
    status = _sh(["git", "status", "-s"], base) or "Clean working tree"
    commits = _sh(["git", "log", "-n", "5", "--oneline"], base) or "No commits yet"
    goal = _active_goal(base)

    rules_file = base / "external_chat" / "EXTERNAL_CHAT_MEMORY.md"
    if not rules_file.is_file():
        rules_file = MASTER_FILE
    rules_txt = rules_file.read_text(encoding="utf-8").strip() if rules_file.is_file() else ""

    header = []
    if rules_txt:
        header.append(rules_txt)
    header.extend([
        f"# Handoff: {base.name} ({branch})",
        "## Status",
        status,
        "## Last 5 Commits",
        commits,
        "## Active Goal",
        goal,
    ])
    used = sum(len(block.splitlines()) for block in header) + 1
    bp_root = _resolve_blueprint_root(base)
    map_budget = max(5, max_lines - used)
    if bp_root is not None:
        half = max(5, map_budget // 2)
        repo_map = build_repo_map(base, max_lines=half)
        bp_map = build_repo_map(bp_root, max_lines=map_budget - half, title=f"BLUEPRINT_MAP (@blueprint/ -> {bp_root.name}):", prefix="@blueprint/")
        lines = ("\n".join(header + [repo_map, bp_map])).splitlines()
    else:
        repo_map = build_repo_map(base, max_lines=map_budget)
        lines = ("\n".join(header + [repo_map])).splitlines()

    if len(lines) > max_lines:
        lines = lines[:max_lines]
    return "\n".join(lines)


def write_and_copy_handoff(root: Path | None = None) -> Path:
    """Sync master rules, write HANDOFF.md, and copy to clipboard."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    sync_memory()
    text = build_handoff(base)
    out = base / "HANDOFF.md"
    out.write_text(text + "\n", encoding="utf-8")
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.clipboard_clear()
        r.clipboard_append(text)
        r.update()
        r.destroy()
    except (ImportError, RuntimeError, OSError):
        subprocess.run(["clip.exe"], input=text.encode("utf-8"), stdin=subprocess.DEVNULL, check=False)
    return out


if __name__ == "__main__":
    dest = write_and_copy_handoff()
    line_cnt = len(dest.read_text(encoding="utf-8").splitlines())
    print(f"Saved {dest} ({line_cnt} lines) and copied to clipboard.")
