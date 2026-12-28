"""Broadcast targets (card #87): pure planning, no Home Assistant needed.

    ./.venv/bin/python tests/test_broadcast_plan.py
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace as NS

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("broadcast_plan", REPO / "broadcast_plan.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["broadcast_plan"] = mod
    spec.loader.exec_module(mod)
    return mod


L = "nexxteq_broadcast"


def _ent(entity_id, labels=(L,), area_id=None, device_id=None, name=None, original_name=None):
    return NS(entity_id=entity_id, labels=set(labels), area_id=area_id,
              device_id=device_id, name=name, original_name=original_name)


def test_only_labelled_sound_entities():
    bp = _load()
    got = bp.plan_targets(
        L,
        [
            _ent("media_player.kitchen", area_id="kitchen", name="Kitchen Speaker"),
            _ent("media_player.office", labels=(), area_id="office"),  # unlabelled
            _ent("light.kitchen", area_id="kitchen"),  # labelled but not a sound device
            _ent("assist_satellite.hub", area_id="living"),
        ],
        device_areas={},
        area_names={"kitchen": "Kitchen", "living": "Living Room"},
        friendly_names={"assist_satellite.hub": "Voice Hub"},
    )
    assert got == [
        {"entity_id": "assist_satellite.hub", "name": "Voice Hub", "area": "Living Room",
         "domain": "assist_satellite"},
        {"entity_id": "media_player.kitchen", "name": "Kitchen Speaker", "area": "Kitchen",
         "domain": "media_player"},
    ]


def test_area_falls_back_to_device_area_and_name_to_entity_id():
    bp = _load()
    got = bp.plan_targets(
        L,
        [_ent("media_player.den_tv", device_id="d1")],
        device_areas={"d1": "den"},
        area_names={"den": "Den"},
        friendly_names={},
    )
    assert got == [{"entity_id": "media_player.den_tv", "name": "den_tv", "area": "Den",
                    "domain": "media_player"}]


def test_no_area_is_none():
    bp = _load()
    got = bp.plan_targets(L, [_ent("media_player.x", original_name="X")], {}, {}, {})
    assert got[0]["area"] is None and got[0]["name"] == "X"


def test_prompt_line():
    bp = _load()
    assert bp.format_prompt_line([]) == ""
    line = bp.format_prompt_line([
        {"entity_id": "a.b", "name": "Voice Hub", "area": "Living Room", "domain": "assist_satellite"},
        {"entity_id": "c.d", "name": "Den TV", "area": None, "domain": "media_player"},
    ])
    assert line.startswith("Broadcast devices (broadcast_message only uses these): ")
    assert "Voice Hub (Living Room)" in line and "Den TV" in line and "(None)" not in line


def test_device_label_counts_and_one_play_per_voice_pe():
    bp = _load()
    got = bp.plan_targets(
        L,
        [
            _ent("assist_satellite.pe", labels=(), device_id="pe"),
            _ent("media_player.pe", labels=(), device_id="pe"),  # same box: skipped
            _ent("media_player.sonos", labels=(), device_id="sonos"),
            _ent("media_player.tv", labels=(), device_id="tv"),  # device not labelled
        ],
        device_areas={}, area_names={}, friendly_names={},
        labelled_devices={"pe", "sonos"},
    )
    assert [t["entity_id"] for t in got] == ["assist_satellite.pe", "media_player.sonos"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
