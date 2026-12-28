"""Tests for prompt_compact.py (loaded by path: the package imports HA)."""
import importlib.util
from pathlib import Path

import yaml

_MOD_PATH = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration" / "prompt_compact.py"
_spec = importlib.util.spec_from_file_location("prompt_compact", _MOD_PATH)
pc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pc)

DYNAMIC = "You ARE equipped to answer questions about the current state of\nthe home."
INTENT = (
    "When controlling Home Assistant always call the intent tools.\n"
    "When a user asks to turn on all devices of a specific type, ask the user to specify an area.\n"
    "This device is not able to start timers."
)
FLOORS = "Home layout — floors and the areas on each floor:\n- Ground Floor:\n    - Kitchen"

# Built the way HA builds it (homeassistant/components/homeassistant/llm.py:
# yaml_util.dump of {names, domain, areas?}), with a made-up house.
ENTITIES = [
    {"names": "Kitchen Lights, Cozinha", "domain": "light", "areas": "Kitchen"},
    {"names": "Dining ", "domain": "light", "areas": "Dining Room, Sala"},
    {"names": "Front Door: Lock", "domain": "lock", "areas": "Hall"},
    {"names": "Sun Next dawn", "domain": "sensor"},
    {"names": "O'Brien's Lamp (left)", "domain": "light", "areas": "Office"},
]


def ha_prompt(entities=ENTITIES):
    static = "\n".join([DYNAMIC, pc.STATIC_HEADER, yaml.dump(entities, allow_unicode=True, sort_keys=False)])
    return f"{static}\n{INTENT}\n\n{FLOORS}"


def test_one_line_per_device_keeps_every_name_domain_and_area():
    out = pc.compact_device_list(ha_prompt())
    assert pc.COMPACT_HEADER in out and pc.STATIC_HEADER not in out
    for line in (
        "- Kitchen Lights, Cozinha (light; Kitchen)",
        "- Dining  (light; Dining Room, Sala)",
        "- Front Door: Lock (lock; Hall)",
        "- Sun Next dawn (sensor)",
        "- O'Brien's Lamp (left) (light; Office)",
    ):
        assert line in out.split("\n"), line
    assert "names:" not in out and "domain:" not in out


def test_text_around_the_list_is_untouched():
    out = pc.compact_device_list(ha_prompt())
    assert out.startswith(DYNAMIC + "\n")
    assert out.endswith(f"\n{INTENT}\n\n{FLOORS}")


def test_it_is_smaller():
    # 5 devices: the longer header eats part of it; a real house saves ~20%.
    before, after = ha_prompt(), pc.compact_device_list(ha_prompt())
    assert len(after) < len(before)


def test_unexpected_keys_leave_the_list_unchanged():
    with_state = [dict(ENTITIES[0], state="on")] + ENTITIES[1:]
    prompt = ha_prompt(with_state)
    assert pc.compact_device_list(prompt) == prompt


def test_no_header_or_bad_yaml_leaves_the_prompt_unchanged():
    assert pc.compact_device_list("no devices here") == "no devices here"
    bad = f"{pc.STATIC_HEADER}\n- names: [unclosed\n\nrest"
    assert pc.compact_device_list(bad) == bad


def test_timer_disclaimer_is_removed_and_nothing_else():
    out = pc.drop_timer_disclaimer(ha_prompt())
    assert pc.TIMER_DISCLAIMER not in out
    assert "ask the user to specify an area." in out
    assert out == ha_prompt().replace("\n" + pc.TIMER_DISCLAIMER, "")


def test_compact_api_prompt_does_both_and_never_raises():
    out = pc.compact_api_prompt(ha_prompt())
    assert pc.COMPACT_HEADER in out and pc.TIMER_DISCLAIMER not in out
    assert pc.compact_api_prompt(None) is None  # type: ignore[arg-type]
    assert pc.compact_api_prompt("") == ""


def test_excluded_tools():
    assert pc.is_excluded_tool("llm__GetDateTime")
    assert pc.is_excluded_tool("intent__HassCancelAllTimers")
    assert pc.is_excluded_tool("HassCancelAllTimers")
    # HA's own broadcast ignores the nexxteq-broadcast label (card #87)
    assert pc.is_excluded_tool("assist_satellite__broadcast")
    for kept in ("intent__HassTurnOn", "assist_satellite__HassBroadcast",
                 "homeassistant__GetLiveContext", "intent__HassStopMoving"):
        assert not pc.is_excluded_tool(kept), kept


if __name__ == "__main__":
    import sys

    import pytest

    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
