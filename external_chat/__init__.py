"""Portable external chat assistant blueprint and tools."""
from __future__ import annotations

import subprocess
from pathlib import Path

APP_NAME = "ChatGate"
BASE_VERSION = "v0.1"


def get_app_version(repo_dir: Path | None = None) -> str:
    root = repo_dir or Path(__file__).resolve().parent.parent
    try:
        cnt = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        if cnt.isdigit() and sha:
            return f"{BASE_VERSION}.{cnt} ({sha})"
    except Exception:  # noqa: BLE001, S110
        pass
    return f"{BASE_VERSION}.0"


APP_VERSION = get_app_version()
