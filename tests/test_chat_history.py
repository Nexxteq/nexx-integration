"""Multi-turn voice: which chat-log turns go to the add-on, and when the
satellite should reopen the mic (card #54).

Loads core/chat_history.py by path (no Home Assistant needed).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location(
        "chat_history", REPO / "core" / "chat_history.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _c(role, content):
    return SimpleNamespace(role=role, content=content)


def test_keeps_user_and_assistant_text_only():
    ch = _load()
    log = [
        _c("system", ""),
        _c("user", "What's the temperature?"),
        _c("assistant", "Which room?"),
        _c("tool_result", None),
        _c("assistant", None),  # tool-call-only turn
        _c("assistant", "   "),
        _c("user", "The office"),
    ]
    assert ch.history_messages(log) == [
        {"role": "user", "content": "What's the temperature?"},
        {"role": "assistant", "content": "Which room?"},
        {"role": "user", "content": "The office"},
    ]


def test_caps_history_and_starts_on_a_user_turn():
    ch = _load()
    log = []
    for i in range(6):
        log += [_c("user", f"q{i}"), _c("assistant", f"a{i}")]
    log.append(_c("user", "last"))
    out = ch.history_messages(log, max_messages=4)
    # last 4 would start on "a4" (assistant): drop it, start on a user turn
    assert out == [
        {"role": "user", "content": "q5"},
        {"role": "assistant", "content": "a5"},
        {"role": "user", "content": "last"},
    ]


def test_empty_log():
    ch = _load()
    assert ch.history_messages([]) == []


def test_asks_follow_up_only_on_a_question():
    ch = _load()
    assert ch.asks_follow_up("Which room?")
    assert ch.asks_follow_up("Qual divisão? ")
    assert ch.asks_follow_up("哪个房间？")
    assert not ch.asks_follow_up("Done.")
    assert not ch.asks_follow_up("The kitchen lights are on.")
    assert not ch.asks_follow_up("")
    assert not ch.asks_follow_up(None)
