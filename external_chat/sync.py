"""Sync master external chat memory rules to the global ~/.external_chat directory."""
import shutil
from pathlib import Path

DEFAULT_GLOBAL_DIR = Path.home() / ".external_chat"
MASTER_FILE = Path(__file__).resolve().parent / "EXTERNAL_CHAT_MEMORY.md"


def sync_memory(target_dir: Path | None = None) -> Path:
    """Copy EXTERNAL_CHAT_MEMORY.md to target_dir (defaults to ~/.external_chat)."""
    dest_dir = Path(target_dir) if target_dir is not None else DEFAULT_GLOBAL_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "EXTERNAL_CHAT_MEMORY.md"
    shutil.copy2(MASTER_FILE, dest_file)
    return dest_file


if __name__ == "__main__":
    synced = sync_memory()
    print(f"Synced master memory to: {synced}")
