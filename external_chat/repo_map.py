"""Compact 1-line-per-file repository map generator."""
import subprocess
from pathlib import Path

IGNORE_DIRS = {
    ".git",
    "backups",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    "node_modules",
}


def build_repo_map(root: Path | None = None, max_lines: int = 35, *, title: str | None = None, prefix: str = "") -> str:
    """Return a compact REPO_MAP string for the given directory."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    entries: list[str] = []

    git_res = subprocess.run(["git", "ls-files"], cwd=base, capture_output=True, text=True, check=False)
    if git_res.returncode == 0 and git_res.stdout.strip():
        candidates = [base / line.strip() for line in sorted(git_res.stdout.splitlines()) if line.strip()]
    else:
        candidates = sorted(base.rglob("*"))

    for path in candidates:
        try:
            rel_path = path.relative_to(base)
        except ValueError:
            continue
        if any(part in IGNORE_DIRS for part in rel_path.parts):
            continue
        if not path.is_file():
            continue
        rel = rel_path.as_posix()
        try:
            line_count = sum(1 for _ in path.open("r", encoding="utf-8", errors="ignore"))
        except OSError:
            line_count = 0
        entries.append(f"- {prefix}{rel} ({line_count}L)")

    if len(entries) > max_lines:
        omitted = len(entries) - (max_lines - 1)
        entries = entries[: max_lines - 1] + [f"- ... (+{omitted} more files)"]

    header = title or f"REPO_MAP ({base.name}):"
    return "\n".join([header] + entries) if entries else f"{header}\n- (empty)"


if __name__ == "__main__":
    print(build_repo_map())
