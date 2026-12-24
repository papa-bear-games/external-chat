"""Compact 1-line-per-file repository map generator."""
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


def build_repo_map(root: Path | None = None, max_lines: int = 35) -> str:
    """Return a compact REPO_MAP string for the given directory."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    entries: list[str] = []

    for path in sorted(base.rglob("*")):
        if any(part in IGNORE_DIRS for part in path.relative_to(base).parts):
            continue
        if not path.is_file():
            continue
        rel = path.relative_to(base).as_posix()
        try:
            line_count = sum(1 for _ in path.open("r", encoding="utf-8", errors="ignore"))
        except OSError:
            line_count = 0
        entries.append(f"- {rel} ({line_count}L)")

    if len(entries) > max_lines:
        omitted = len(entries) - (max_lines - 1)
        entries = entries[: max_lines - 1] + [f"- ... (+{omitted} more files)"]

    header = f"REPO_MAP ({base.name}):"
    return "\n".join([header] + entries) if entries else f"{header}\n- (empty)"


if __name__ == "__main__":
    print(build_repo_map())
