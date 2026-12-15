"""Assist Speaker ID is optional: without it (or on any failure) nothing changes.

Loads core/speaker.py by path, like test_identity.py. Runnable directly:

    ./.venv/bin/python tests/test_speaker.py
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("speaker", REPO / "core" / "speaker.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["speaker"] = mod  # dataclasses look their module up here
    spec.loader.exec_module(mod)
    return mod


def _getter(result):
    return lambda hass: result


def test_not_installed_means_no_speaker():
    sp = _load()
    assert sp._load_get_speaker() is None  # speaker_id is not installed here
    assert sp.current_speaker(object()) is None
    assert sp.resolve_user_id(None, None) == "default_user"
    assert sp.extra_prompt(None, None) == ""


def test_lookup_failure_means_no_speaker():
    sp = _load()

    def boom(hass):
        raise RuntimeError("speaker service down")

    assert sp.current_speaker(object(), boom) is None


def test_unknown_or_missing_speaker_is_none():
    sp = _load()
    assert sp.current_speaker(object(), _getter(None)) is None
    assert sp.current_speaker(object(), _getter(SimpleNamespace(speaker=None))) is None
    assert sp.current_speaker(object(), _getter(SimpleNamespace(speaker=""))) is None


def test_recognised_speaker():
    sp = _load()
    got = sp.current_speaker(
        object(), _getter(SimpleNamespace(speaker="rui", name="Rui", user_id="u1"))
    )
    assert got == sp.Speaker(user_id="u1", name="Rui")


def test_speaker_without_linked_user_keeps_default_user():
    sp = _load()
    got = sp.current_speaker(object(), _getter(SimpleNamespace(speaker="rui", name=None)))
    assert got == sp.Speaker(user_id=None, name="rui")
    assert sp.resolve_user_id(None, got) == "default_user"


def test_context_user_wins_over_speaker():
    sp = _load()
    speaker = sp.Speaker(user_id="voice-user", name="Rui")
    assert sp.resolve_user_id("app-user", speaker) == "app-user"
    assert sp.resolve_user_id(None, speaker) == "voice-user"


def test_extra_prompt():
    sp = _load()
    speaker = sp.Speaker(user_id="u1", name="Rui")
    assert sp.extra_prompt("The person speaking is Rui.", speaker) == "The person speaking is Rui."
    assert sp.extra_prompt("  ", speaker) == "The person speaking is Rui."
    assert sp.extra_prompt("Be brief.", None) == "Be brief."


def test_conversation_never_switches_ha_context_user():
    source = (REPO / "conversation.py").read_text()
    assert " Context(" not in source  # never a new HA Context (LLMContext is fine)
    assert "current_speaker(self.hass)" in source


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
