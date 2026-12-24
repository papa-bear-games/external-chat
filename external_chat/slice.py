"""One-command live target-file slicer and clipboard copier for external AI chats."""
import subprocess
import sys
from pathlib import Path


def build_slice(paths: list[str], root: Path | None = None) -> str:
    """Format exact live file contents (with line numbers) for the requested paths."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    blocks: list[str] = []

    for raw in paths:
        target = (base / raw).resolve()
        if not target.is_file():
            blocks.append(f"### {raw}\n(File not found)")
            continue
        lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        numbered = "\n".join(f"{idx:4d} | {line}" for idx, line in enumerate(lines, start=1))
        rel = target.relative_to(base).as_posix() if target.is_relative_to(base) else raw
        blocks.append(f"### {rel} ({len(lines)}L)\n```text\n{numbered}\n```")

    return "\n\n".join(blocks)

def copy_slice(paths: list[str], root: Path | None = None) -> str:
    """Build slice text and copy it to the Windows clipboard."""
    text = build_slice(paths, root=root)
    subprocess.run(["clip.exe"], input=text.encode("utf-16le"), check=False)
    return text

def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("Usage: slice <file1> [file2 ...]")
        raise SystemExit(1)
    text = copy_slice(args)
    line_count = len(text.splitlines())
    print(f"Copied {len(args)} file slice(s) ({line_count} lines) to Windows clipboard!")

if __name__ == "__main__":
    main()
