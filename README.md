# external-chat

A standalone, repository-agnostic desktop gatekeeper and workflow toolset (`handoff`, `slice`, `gate`, `apply_patch`) for Windows that keeps AI coding sessions synchronized with any local Git repository -- enforcing zero-guessing file inspection, atomic micro-patches with automatic rollback, and test-gated commits.

## Prerequisites
- **Windows 10 or 11** with PowerShell
- **Python 3.10+** on `PATH` (standard library only, including `tkinter` -- zero third-party `pip` dependencies required to run, except the optional Google AI Mode provider below)
- **Git** initialized in any target repository you work on
- **Optional:** `ruff` and `pytest` (automatically run during `apply_patch` when a target repo contains `pyproject.toml` or `tests/`), or [Claude CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`) for the `claude-cli` provider

## Installation
1. **Clone the repository:**
   ```powershell
   git clone https://github.com/papa-bear-games/external-chat.git
   cd external-chat
   ```
2. **Register the CLI launchers on your Windows User `PATH`:**
   ```powershell
   .\install.ps1
   ```
   This generates portable `%~dp0` batch launchers (`handoff.bat`, `slice.bat`, `gate.bat`, `apply_patch.bat`) and adds the folder to your User `PATH`. Open a new terminal window after running `install.ps1`.

## How to Run and Use
Open a terminal inside **any** local Git repository you want to work on:

1. **Generate a repository handoff snapshot:**
   ```powershell
   handoff
   ```
   This writes `HANDOFF.md` (current branch, `git status`, last 5 commits, `.hitch/CURRENT_WORK.md` checklist, and `REPO_MAP`), syncs `EXTERNAL_CHAT_MEMORY.md` to `~/.external_chat/`, and copies the handoff prompt to your clipboard.
2. **Launch the desktop Gate GUI:**
   ```powershell
   gate
   ```
   (Or run `python -m external_chat.ai_gate` directly.)
3. **Choose your mode in the Gate window:**
   - **Clipboard Mode (any web AI chat):** Paste your clipboard (`handoff`) into your AI chat along with your goal. When the AI replies with a `slice` or `patch` block, copy it and click **Paste & Execute** (`Ctrl+Enter`) in Gate. (The input box is hidden while **Auto-Execute** is checked; uncheck it to paste, review, and execute by hand.) Gate applies the slice/patch, runs linters/tests, commits, and copies the receipt back to your clipboard.
   - **API Mode & Auto-Loop:** Switch the mode toggle to **API**, pick a provider (`local`, `google`, or `claude-cli`), and click the **API / Env Config** button in the header to enter your endpoint URL or API key (stored globally outside your repos in `~/.external_chat/global.env`). Enable **Auto-Loop** to execute multi-patch checklists automatically until `done`.
   - **Google AI Mode in the browser (`google-web`, no API key):** Run `python -m pip install playwright` once (it uses your installed Chrome or Edge). Add open `[ ]` items to `.hitch/CURRENT_WORK.md` or type a goal in the API tab, then click **Start Google AI Mode**. Gate opens a browser window, sends the handoff, and relays replies and gate results until `done`, **Stop**, or 25 rounds. Patches are committed without asking. The browser runs openly as automated; if Google shows a verification page, the run stops. Google's terms restrict automated use, so access may be blocked. If the page layout changes, set `WEB_CHAT_INPUT_SELECTOR` / `WEB_CHAT_CODE_SELECTOR` in `~/.external_chat/global.env`.

## The 4-Step Gate Workflow
1. **Handoff (`handoff`):** Captures live repo state and active checklist items.
2. **Slice (`slice`):** Gate reads exact requested files with line numbers so the AI never guesses code.
3. **Patch (`patch`):** Gate validates repo boundaries, verifies exact `===OLD===` matches, applies edits atomically (with full rollback on failure), runs `ruff` / `pytest`, and creates a Git commit.
4. **Verify:** Receipt or error details are returned for the next step.

## License
[MIT](LICENSE) - Copyright (c) 2026 Papa Bear Games.
