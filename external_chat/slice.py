"""One-command live target-file slicer and clipboard copier for external AI chats."""
import json
import subprocess
import sys
from pathlib import Path


def _resolve_blueprint_root(base: Path) -> Path | None:
    link = base / ".hitch" / "blueprint_link.json"
    if not link.is_file():
        return None
    try:
        data = json.loads(link.read_text(encoding="utf-8-sig"))
        raw = data.get("blueprint_root")
        if isinstance(raw, str) and raw.strip():
            candidate = Path(raw.strip())
            bp = (candidate if candidate.is_absolute() else (base / candidate)).resolve()
            return bp if bp.is_dir() else None
    except (OSError, ValueError):
        return None
    return None


def build_slice(paths: list[str], root: Path | None = None) -> str:
    """Format exact live file contents (with line numbers) for the requested paths."""
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    blocks: list[str] = []

    bp_root = _resolve_blueprint_root(base)
    for raw in paths:
        if raw.startswith("@blueprint/"):
            if bp_root is None:
                blocks.append(f"### {raw}\n(No .hitch/blueprint_link.json configured)")
                continue
            rel_bp = raw[len("@blueprint/"):].lstrip("/\\")
            target = (bp_root / rel_bp).resolve()
            if not target.is_relative_to(bp_root) or not target.is_file():
                blocks.append(f"### {raw}\n(Blueprint file not found or out of bounds)")
                continue
            lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
            numbered = "\n".join(f"{idx:4d} | {line}" for idx, line in enumerate(lines, start=1))
            blocks.append(f"### {raw} ({len(lines)}L - READ-ONLY BLUEPRINT)\n```text\n{numbered}\n```")
            continue
        path_part, span = (raw.rsplit(":", 1) if ":" in raw and "-" in raw.rsplit(":", 1)[1] else (raw, ""))
        target = (base / path_part).resolve()
        if not target.is_file():
            blocks.append(f"### {raw}\n(File not found)")
            continue
        all_lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        s_idx, e_idx = 1, len(all_lines)
        if span:
            a, b = span.split("-", 1)
            if a.isdigit() and b.isdigit():
                s_idx, e_idx = max(1, int(a)), min(len(all_lines), int(b))
        numbered = "\n".join(f"{idx:4d} | {all_lines[idx - 1]}" for idx in range(s_idx, e_idx + 1))
        rel = target.relative_to(base).as_posix() if target.is_relative_to(base) else path_part
        hdr = f"{rel}:{s_idx}-{e_idx}" if span else f"{rel} ({len(all_lines)}L)"
        t3 = chr(96) * 3
        blocks.append(f"### {hdr}\n{t3}text\n{numbered}\n{t3}")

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
