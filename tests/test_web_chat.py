"""Tests for the browser-driven web chat provider (no browser needed)."""
from pathlib import Path

import pytest

from external_chat import web_chat
from external_chat.web_chat import (
    HALT_PREFIX,
    WebChat,
    WebChatError,
    blocked_reason,
    compose_message,
    pick_packet,
)

PACKET = "===ACTION===\nslice\n===ID===\nS1\n===FILES===\na.py\n===END==="


def test_pick_packet_takes_last_complete_packet() -> None:
    assert pick_packet(["print('hi')", PACKET, "===ACTION===\nslice"]) == PACKET
    assert pick_packet(['{"action": "done", "summary": "x"}'])
    assert pick_packet(["plain text", '{"a": 1}']) == ""
    assert pick_packet([PACKET.replace("a.py", "\u00a0a.py")]).splitlines()[5] == " a.py"


def test_blocked_reason_flags_verification_and_consent_pages() -> None:
    assert "verification" in blocked_reason("https://www.google.com/sorry/index?continue=x")
    assert "consent" in blocked_reason("https://consent.google.com/m?continue=x")
    assert blocked_reason("https://www.google.com/search?udm=50") == ""


def test_compose_message_sends_rules_once() -> None:
    system = "# External Chat Assistant Rules\nR\n\nActive target repository name: 'x'. strict"
    first = compose_message([{"role": "user", "content": "# External Chat Assistant Rules\nR\n# Handoff"}], system)
    assert first.count("# External Chat Assistant Rules") == 1 and "strict" in first
    later = compose_message([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}], system)
    assert later == "c"


def test_missing_browser_window_stops_the_loop(tmp_path: Path) -> None:
    chat = WebChat()
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
    with pytest.raises(WebChatError, match=HALT_PREFIX):
        chat.ask(msgs, "", {})
    chat.close()


def test_google_web_provider_runs_reply_through_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from external_chat.ai_gate import run_api_turn

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(web_chat.WEB_CHAT, "ask", lambda *_a: PACKET)
    ok, reply, out = run_api_turn("go", "google-web", [], tmp_path, run_commit=False)
    assert ok and reply == PACKET and "x = 1" in out
