"""Broadcast HA side (card #87) with fake registries: label creation,
`_broadcast_targets` data, api_prompt line. Runnable directly:

    ./.venv/bin/python tests/test_broadcast.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
PKG = "nexx_broadcast_under_test"


class FakeLabels:
    def __init__(self, labels=None, fail=False):
        self.labels = dict(labels or {})
        self.fail = fail
        self.created = []

    def async_get_label(self, label_id):
        return self.labels.get(label_id)

    def async_get_label_by_name(self, name):
        return next((l for l in self.labels.values() if l.name == name), None)

    def async_create(self, name, **kw):
        if self.fail:
            raise RuntimeError("registry broken")
        label = NS(label_id=name.replace("-", "_"), name=name, **kw)
        self.labels[label.label_id] = label
        self.created.append(label)
        return label


def _load(labels, entities=(), devices=None, areas=(), states=None, pipeline=None):
    """Load broadcast.py with fake HA modules around it."""
    for name in [n for n in sys.modules if n.startswith(PKG)]:
        del sys.modules[name]
    fakes = {
        "homeassistant": {},
        "homeassistant.const": {"ATTR_FRIENDLY_NAME": "friendly_name"},
        "homeassistant.core": {"HomeAssistant": object, "callback": lambda f: f},
        "homeassistant.helpers": {},
        "homeassistant.helpers.label_registry": {"async_get": lambda h: labels},
        "homeassistant.helpers.entity_registry": {
            "async_get": lambda h: "ER",
            "async_entries_for_label": lambda reg, lid: [e for e in entities if lid in e.labels],
        },
        "homeassistant.helpers.device_registry": {
            "async_get": lambda h: NS(async_get=lambda d: (devices or {}).get(d))},
        "homeassistant.helpers.area_registry": {
            "async_get": lambda h: NS(async_list_areas=lambda: list(areas))},
        "homeassistant.components": {},
        "homeassistant.components.assist_pipeline": {
            "async_get_pipeline": (lambda h: pipeline) if pipeline else _no_pipeline},
    }
    saved = {n: sys.modules.get(n) for n in fakes}

    def swap(install):
        for name, attrs in fakes.items():
            if install:
                fake = types.ModuleType(name)
                fake.__path__ = []
                vars(fake).update(attrs)
                sys.modules[name] = fake
            elif saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]

    swap(True)
    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(REPO)]
    sys.modules[PKG] = pkg
    try:
        spec = importlib.util.spec_from_file_location(f"{PKG}.broadcast", REPO / "broadcast.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        swap(False)

    def run(fn, *a):
        """Call fn with the fake HA modules installed (house_voice imports lazily)."""
        swap(True)
        try:
            out = fn(*a)
            return asyncio.run(out) if asyncio.iscoroutine(out) else out
        finally:
            swap(False)

    st = states or {}
    hass = NS(states=NS(get=lambda eid: st.get(eid)))
    mod.run = run
    return mod, hass


def _no_pipeline(hass):
    raise KeyError("assist_pipeline not loaded")


LABEL = NS(label_id="nexxteq_broadcast", name="nexxteq-broadcast")


def _ent(eid, labels=("nexxteq_broadcast",), area_id=None, device_id=None):
    return NS(entity_id=eid, labels=set(labels), area_id=area_id, device_id=device_id,
              name=None, original_name=None)


def test_label_created_when_missing():
    labels = FakeLabels()
    mod, hass = _load(labels)
    mod.async_ensure_broadcast_label(hass)
    assert [l.name for l in labels.created] == ["nexxteq-broadcast"]
    assert labels.created[0].label_id == "nexxteq_broadcast"
    mod.async_ensure_broadcast_label(hass)  # second start: no duplicate
    assert len(labels.created) == 1


def test_existing_label_is_kept_and_errors_never_raise():
    labels = FakeLabels({"nexxteq_broadcast": LABEL})
    mod, hass = _load(labels)
    mod.async_ensure_broadcast_label(hass)
    assert labels.created == []
    broken = FakeLabels(fail=True)
    mod, hass = _load(broken)
    mod.async_ensure_broadcast_label(hass)  # logged, not raised


def test_primitive_returns_labelled_devices_and_house_voice():
    entities = [
        _ent("media_player.kitchen_display", device_id="dev1"),
        _ent("assist_satellite.voice_hub", area_id="living"),
        _ent("media_player.office", labels=()),
    ]
    mod, hass = _load(
        FakeLabels({"nexxteq_broadcast": LABEL}),
        entities=entities,
        devices={"dev1": NS(area_id="kitchen")},
        areas=[NS(id="kitchen", name="Kitchen"), NS(id="living", name="Living Room")],
        states={
            "media_player.kitchen_display": NS(state="idle", attributes={"friendly_name": "Kitchen Display"}),
            "assist_satellite.voice_hub": NS(state="idle", attributes={"friendly_name": "Voice Hub"}),
        },
        pipeline=NS(tts_engine="tts.piper", tts_language="en", tts_voice="en_US-amy"),
    )
    got = mod.run(mod.broadcast_targets, hass, {})
    assert got["success"] is True
    data = got["data"]
    assert (data["tts_engine"], data["tts_language"], data["tts_voice"]) == ("tts.piper", "en", "en_US-amy")
    assert [d["entity_id"] for d in data["devices"]] == [
        "assist_satellite.voice_hub", "media_player.kitchen_display"]
    kd = data["devices"][1]
    assert kd == {"entity_id": "media_player.kitchen_display", "name": "Kitchen Display",
                  "area": "Kitchen", "domain": "media_player", "state": "idle"}
    line = mod.broadcast_prompt_line(hass)
    assert "Kitchen Display (Kitchen)" in line and "Voice Hub (Living Room)" in line
    assert "office" not in line


def test_no_label_no_pipeline():
    mod, hass = _load(FakeLabels())
    got = mod.run(mod.broadcast_targets, hass, {})
    assert got == {"success": True, "data": {"devices": [], "tts_engine": None,
                                              "tts_language": None, "tts_voice": None}}
    assert mod.broadcast_prompt_line(hass) == ""


def test_missing_state_is_unavailable():
    mod, hass = _load(FakeLabels({"nexxteq_broadcast": LABEL}), entities=[_ent("media_player.gone")])
    dev = mod.run(mod.broadcast_targets, hass, {})["data"]["devices"][0]
    assert dev["state"] == "unavailable" and dev["name"] == "gone"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
