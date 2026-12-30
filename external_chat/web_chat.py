"""Browser-driven chat provider: relays turns to a web AI chat page through Playwright.

It runs openly as an automated browser. It does not imitate human timing, hide automation,
or get past verification pages: any such page stops the run and is reported to the user.
"""
from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any

WEB_CHAT_URL = "https://www.google.com/search?udm=50"
INPUT_SELECTOR = "textarea:visible, [contenteditable='true']:visible"
CODE_SELECTOR = "pre"
PROFILE_DIR = Path.home() / ".external_chat" / "browser_profile"
HALT_PREFIX = "WEB CHAT STOPPED"
REPLY_TIMEOUT = 300.0
PACKET_QUIET = 3.0  # seconds without page changes before a complete packet counts as final
PROSE_QUIET = 20.0  # longer, so a static "thinking" message is not taken for the reply
FENCE_RULE = "Put the packet inside ONE fenced code block."
REFENCE = "Your packet was not inside a fenced code block, so its spacing was lost. Resend the same packet inside ONE fenced code block."


class WebChatError(RuntimeError):
    """A problem that retrying cannot fix; the loop must stop."""

    def __init__(self, msg: str) -> None:
        super().__init__(f"{HALT_PREFIX}: {msg}")


def is_complete_packet(text: str) -> bool:
    if "===ACTION===" in text:
        return "===END===" in [ln.strip() for ln in text.splitlines()]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and "action" in data


def pick_packet(blocks: list[str]) -> str:
    """Return the last complete packet among code blocks, or an empty string."""
    for raw in reversed(blocks):
        text = raw.replace("\u00a0", " ").strip("\n")
        if is_complete_packet(text.strip()):
            return text
    return ""


def blocked_reason(url: str) -> str:
    low = url.lower()
    if "/sorry/" in low:
        return "Google is asking for verification. Automated use was refused; the run will not try to get past it."
    if "://consent." in low or "://accounts." in low:
        return "Google is showing a consent or sign-in page. Complete it in the browser window, then press Start again."
    return ""


def compose_message(messages: list[dict[str, str]], system_prompt: str) -> str:
    """The page keeps the thread itself, so only the newest message is sent (plus the rules on turn one)."""
    text = messages[-1]["content"].strip()
    if len(messages) > 1:
        return text
    rules = system_prompt.strip()
    if text.startswith("# External Chat Assistant Rules"):  # the handoff already carries the rules file
        rules = rules[max(0, rules.rfind("Active target repository name:")) :]
    return f"{text}\n\n{rules}\n{FENCE_RULE}".strip()


class WebChat:
    """Owns the browser on one dedicated thread, as Playwright's sync API requires."""

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pw: Any = None
        self._ctx: Any = None
        self._page: Any = None

    def ask(self, messages: list[dict[str, str]], system_prompt: str, cfg: dict[str, str]) -> str:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
            box: queue.Queue = queue.Queue()
            self._jobs.put((messages, system_prompt, cfg, box))
            ok, value = box.get()
        if ok:
            return value
        raise value

    def close(self) -> None:
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while (job := self._jobs.get()) is not None:
            messages, system_prompt, cfg, box = job
            try:
                box.put((True, self._turn(messages, system_prompt, cfg)))
            except WebChatError as exc:
                box.put((False, exc))
            except Exception as exc:  # noqa: BLE001
                box.put((False, WebChatError(f"{type(exc).__name__}: {str(exc)[:400]}")))
        try:
            if self._ctx is not None:
                self._ctx.close()
            if self._pw is not None:
                self._pw.stop()
        except Exception:  # noqa: BLE001, S110
            pass

    def _launch(self) -> None:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError as exc:
            raise WebChatError("Playwright is not installed. Run: python -m pip install playwright") from exc
        if self._pw is None:
            self._pw = sync_playwright().start()
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        last: Exception | None = None
        for channel in ("chrome", "msedge", None):
            try:
                self._ctx = self._pw.chromium.launch_persistent_context(str(PROFILE_DIR), headless=False, channel=channel, no_viewport=True)
                return
            except Error as exc:
                last = exc
        raise WebChatError(f"Could not open Chrome or Edge: {str(last)[:300]}")

    def _open_thread(self, url: str) -> None:
        try:
            if self._ctx is None:
                raise RuntimeError("no browser yet")
            page = self._ctx.new_page()
        except Exception:  # noqa: BLE001  # first use, or the user closed the window
            self._launch()
            page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        if self._page is not None and self._page is not page and not self._page.is_closed():
            self._page.close()
        self._page = page
        page.goto(url, wait_until="domcontentloaded")

    def _turn(self, messages: list[dict[str, str]], system_prompt: str, cfg: dict[str, str]) -> str:
        if len(messages) <= 1:
            self._open_thread(cfg.get("WEB_CHAT_URL") or WEB_CHAT_URL)
        elif self._page is None or self._page.is_closed():
            raise WebChatError("The browser window was closed. Press Start to begin a new thread.")
        in_sel = cfg.get("WEB_CHAT_INPUT_SELECTOR") or INPUT_SELECTOR
        code_sel = cfg.get("WEB_CHAT_CODE_SELECTOR") or CODE_SELECTOR
        packet, prose = self._exchange(compose_message(messages, system_prompt), in_sel, code_sel)
        if not packet and "===ACTION===" in prose and "===END===" in prose:
            packet, prose = self._exchange(REFENCE, in_sel, code_sel)
            if not packet:
                return "Reply had no packet inside a fenced code block."
        return packet or prose

    def _check_blocked(self) -> None:
        reason = blocked_reason(self._page.url)
        if reason:
            raise WebChatError(reason)

    def _exchange(self, text: str, in_sel: str, code_sel: str) -> tuple[str, str]:
        page = self._page
        tag = f"[turn {uuid.uuid4().hex[:8]}]"  # marks where our message ends and the reply starts
        msg = f"{text}\n{tag}"
        self._check_blocked()
        box = page.locator(in_sel).last
        try:
            box.wait_for(state="visible", timeout=30000)
        except Exception as exc:
            self._check_blocked()
            if "not currently available" in page.locator("body").inner_text():
                raise WebChatError("Google says AI Mode is not available for this browser or account. Signing in in the browser window may help.") from exc
            raise WebChatError("Could not find the chat's message box. The page layout may have changed.") from exc
        seen_blocks = page.locator(code_sel).count()
        box.fill(msg)
        held = box.evaluate("e => 'value' in e ? e.value : e.innerText")
        if tag not in held:
            raise WebChatError(f"The message ({len(msg)} characters) is longer than the chat page accepts.")
        box.press("Enter")
        return self._await_reply(tag, seen_blocks, code_sel)

    def _await_reply(self, tag: str, seen_blocks: int, code_sel: str) -> tuple[str, str]:
        page = self._page
        deadline = time.monotonic() + REPLY_TIMEOUT
        last, changed = None, time.monotonic()
        while time.monotonic() < deadline:
            page.wait_for_timeout(500)
            self._check_blocked()
            blocks = page.locator(code_sel).all_inner_texts()[seen_blocks:]
            _, found, after = page.locator("body").inner_text().partition(tag)
            prose = after.strip() if found else ""
            if (blocks, prose) != last:
                last, changed = (blocks, prose), time.monotonic()
                continue
            quiet = time.monotonic() - changed
            packet = pick_packet(blocks)
            if packet and quiet >= PACKET_QUIET:
                return packet, prose
            if (prose or blocks) and quiet >= PROSE_QUIET:
                return "", prose or "\n".join(blocks)
        raise WebChatError(f"No reply was found on the page within {int(REPLY_TIMEOUT)} seconds.")


WEB_CHAT = WebChat()
