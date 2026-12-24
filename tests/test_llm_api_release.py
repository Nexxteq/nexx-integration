"""The turn's tool API outlives the reply by a short delay (card #74).

The add-on may answer "Done." at once and finish the model's second call in the
background (SKIP_SECOND_CALL); tools that call asks for come back through
/api/hga/tool_callback/{conversation_id}, so the registration must still be there.
A follow-up turn reuses the conversation id: the delayed release of an older
turn must not drop the newer turn's registration.

Loads core/runtime.py by path (no Home Assistant needed).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("nexx_runtime", REPO / "core" / "runtime.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up
    spec.loader.exec_module(mod)
    return mod


def _data(rt):
    return rt.HGAData(addon_client=object())


def test_release_drops_the_turns_registration():
    rt = _load()
    data = _data(rt)
    api = object()
    data.register_llm_api("c1", api)
    data.release_llm_api("c1", api)
    assert data.get_llm_api("c1") is None


def test_release_keeps_a_newer_turns_registration():
    rt = _load()
    data = _data(rt)
    old, new = object(), object()
    data.register_llm_api("c1", old)
    data.register_llm_api("c1", new)  # follow-up turn, same conversation id
    data.release_llm_api("c1", old)  # the first turn's delayed release fires
    assert data.get_llm_api("c1") is new


def test_release_delay_covers_the_add_ons_background_call():
    rt = _load()
    # The add-on caps its background call at 30 s (core/agent_loop.py LATE_CALL_TIMEOUT_S).
    assert rt.LLM_API_RELEASE_DELAY_SECONDS >= 45
