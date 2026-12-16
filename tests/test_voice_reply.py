"""Voice turns (Assist satellites) ask for short spoken replies; text turns don't.

Loads core/voice_reply.py by path. Runnable directly:

    ./.venv/bin/python tests/test_voice_reply.py
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("voice_reply", REPO / "core" / "voice_reply.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_satellite_turn_gets_the_voice_rule():
    vr = _load()
    turn = SimpleNamespace(satellite_id="assist_satellite.voice_pe", device_id="abc")
    assert vr.voice_prompt(turn) == vr.VOICE_REPLY_PROMPT


def test_device_only_turn_counts_as_voice():
    vr = _load()
    assert vr.is_voice_turn(SimpleNamespace(satellite_id=None, device_id="abc"))


def test_typed_turn_is_unchanged():
    vr = _load()
    assert vr.voice_prompt(SimpleNamespace(satellite_id=None, device_id=None)) == ""
    assert vr.voice_prompt(SimpleNamespace()) == ""  # older HA without the fields


def test_rule_asks_for_short_plain_speech():
    vr = _load()
    rule = vr.VOICE_REPLY_PROMPT.lower()
    assert "spoken aloud" in rule and "one" in rule and "sentence" in rule
    assert "no lists" in rule and "markdown" in rule


def test_conversation_appends_the_voice_rule_after_the_turn_prompt():
    source = (REPO / "conversation.py").read_text()
    assert "voice_prompt(user_input)" in source
    assert source.index("turn_prompt = extra_prompt(") < source.index("voice_prompt(user_input)")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
