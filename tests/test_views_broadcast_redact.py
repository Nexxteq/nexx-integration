"""The tool-callback log never carries spoken message text (card #87)."""
from __future__ import annotations

import ha_stubs

root = ha_stubs.load_root_package()


def test_spoken_messages_are_redacted():
    r = root._redact_tool_args
    assert r("_broadcast_play", {"message": "secret", "entity_ids": ["a.b"]}) == {
        "message": "<redacted>", "entity_ids": ["a.b"]}
    args = {"domain": "tts", "service": "speak",
            "service_data": {"entity_id": "tts.x", "message": "secret"}}
    assert r("_call_service", args)["service_data"]["message"] == "<redacted>"
    assert args["service_data"]["message"] == "secret"  # caller's dict untouched
    ann = {"domain": "assist_satellite", "service": "announce", "service_data": {"message": "s"}}
    assert r("_call_service", ann)["service_data"]["message"] == "<redacted>"


def test_other_calls_unchanged():
    r = root._redact_tool_args
    args = {"domain": "light", "service": "turn_on", "service_data": {"entity_id": "light.x"}}
    assert r("_call_service", args) is args
    assert r("_get_states", None) is None
