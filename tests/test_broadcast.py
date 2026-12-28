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


def _load(labels, entities=(), devices=None, areas=(), states=None, pipeline=None,
          labelled_devices=(), tts_fail=False):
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
            "async_get": lambda h: NS(async_get=lambda eid: next(
                (e for e in entities if e.entity_id == eid), None)),
            "async_entries_for_label": lambda reg, lid: [e for e in entities if lid in e.labels],
            "async_entries_for_device": lambda reg, did: [e for e in entities if e.device_id == did],
        },
        "homeassistant.helpers.device_registry": {
            "async_get": lambda h: NS(async_get=lambda d: (devices or {}).get(d)),
            "async_entries_for_label": lambda reg, lid: [NS(id=d) for d in labelled_devices]},
        "homeassistant.helpers.area_registry": {
            "async_get": lambda h: NS(async_list_areas=lambda: list(areas))},
        "homeassistant.components": {},
        "homeassistant.components.tts": {"generate_media_source_id": _media_id(tts_fail)},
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
    calls = []

    async def async_call(domain, service, data, blocking=False):
        calls.append((domain, service, data))
        if data.get("entity_id") in FAIL_PLAY:
            raise RuntimeError("satellite busy")
        if data.get("entity_id") in SLOW_PLAY:
            await asyncio.sleep(30)

    hass = NS(states=NS(get=lambda eid: st.get(eid)), calls=calls,
              services=NS(async_call=async_call),
              async_create_task=lambda coro, name=None: asyncio.get_running_loop().create_task(coro))
    mod.run = run
    return mod, hass


def _media_id(fail):
    def gen(hass, message, engine=None, language=None, options=None):
        if fail or not engine:
            raise ValueError("Invalid TTS provider selected")
        return f"media-source://tts/{engine}?message={message}&language={language}&options={options}"
    return gen


def _no_pipeline(hass):
    raise KeyError("assist_pipeline not loaded")


LABEL = NS(label_id="nexxteq_broadcast", name="nexxteq-broadcast")
FAIL_PLAY = {"assist_satellite.busy"}
SLOW_PLAY = {"assist_satellite.voice_hub"}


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


def _house(**kw):
    entities = [
        _ent("media_player.kitchen_display"),
        _ent("assist_satellite.voice_hub"),
        _ent("assist_satellite.busy"),
        _ent("media_player.office", labels=()),
    ]
    states = {
        "media_player.kitchen_display": NS(state="idle", attributes={"supported_features": 1048576 | 512}),
        "assist_satellite.voice_hub": NS(state="idle", attributes={}),
        "assist_satellite.busy": NS(state="idle", attributes={}),
        "media_player.office": NS(state="idle", attributes={}),
    }
    return _load(FakeLabels({"nexxteq_broadcast": LABEL}), entities=entities, states=states,
                 pipeline=kw.pop("pipeline", NS(tts_engine="tts.piper", tts_language="en", tts_voice="amy")),
                 **kw)


def test_play_speaks_on_labelled_and_refuses_others():
    mod, hass = _house()
    mod.PLAY_ERROR_WAIT_S = 0.05
    got = mod.run(mod.broadcast_play, hass, {
        "message": "Dinner is ready",
        "entity_ids": ["media_player.kitchen_display", "assist_satellite.voice_hub",
                       "assist_satellite.busy", "media_player.office"],
    })
    data = got["data"]
    # slow announce still counts as started (it plays in the background)
    assert data["started"] == ["media_player.kitchen_display", "assist_satellite.voice_hub"]
    assert {f["entity_id"]: f["error"] for f in data["failed"]} == {
        "media_player.office": "not a broadcast device", "assist_satellite.busy": "satellite busy"}
    played = {c[2]["entity_id"]: c for c in hass.calls}
    assert "media_player.office" not in played
    assert played["assist_satellite.voice_hub"][:2] == ("assist_satellite", "announce")
    assert played["assist_satellite.voice_hub"][2]["message"] == "Dinner is ready"
    dom, svc, mp = played["media_player.kitchen_display"]
    assert (dom, svc) == ("media_player", "play_media")
    assert mp["announce"] is True and mp["media_content_type"] == "music"
    assert mp["media_content_id"].startswith("media-source://tts/tts.piper?message=Dinner is ready")
    assert "language=en" in mp["media_content_id"] and "'voice': 'amy'" in mp["media_content_id"]


def test_play_skips_the_device_being_spoken_to_when_others_play():
    entities = [_ent("assist_satellite.hub", device_id="hub"), _ent("media_player.kitchen")]
    states = {"assist_satellite.hub": NS(state="idle", attributes={}),
              "media_player.kitchen": NS(state="idle", attributes={})}
    mod, hass = _load(FakeLabels({"nexxteq_broadcast": LABEL}), entities=entities, states=states,
                      pipeline=NS(tts_engine="tts.piper", tts_language="en", tts_voice=None))
    mod.PLAY_ERROR_WAIT_S = 0.05
    data = mod.run(mod.broadcast_play, hass, {
        "message": "Hi", "entity_ids": ["assist_satellite.hub", "media_player.kitchen"],
        "_source_device_id": "hub"})["data"]
    assert data["started"] == ["media_player.kitchen"] and data["here"] == ["assist_satellite.hub"]
    # asked for that device alone: it plays
    hass.calls.clear()
    data = mod.run(mod.broadcast_play, hass, {
        "message": "Hi", "entity_ids": ["assist_satellite.hub"], "_source_device_id": "hub"})["data"]
    assert data["started"] == ["assist_satellite.hub"] and data["here"] == []


def test_play_without_engine_fails_media_players_only():
    mod, hass = _house(pipeline=None)
    mod.PLAY_ERROR_WAIT_S = 0.05
    data = mod.run(mod.broadcast_play, hass, {
        "message": "Hi", "entity_ids": ["media_player.kitchen_display", "assist_satellite.voice_hub"]})["data"]
    assert data["started"] == ["assist_satellite.voice_hub"]
    assert data["failed"][0]["entity_id"] == "media_player.kitchen_display"


def test_play_needs_message_and_targets():
    mod, hass = _house()
    assert mod.run(mod.broadcast_play, hass, {"message": " ", "entity_ids": ["a.b"]})["success"] is False
    assert mod.run(mod.broadcast_play, hass, {"message": "x", "entity_ids": []})["success"] is False


def test_device_label_is_enough():
    entities = [_ent("assist_satellite.pe", labels=(), device_id="pe"),
                _ent("media_player.pe", labels=(), device_id="pe")]
    mod, hass = _load(FakeLabels({"nexxteq_broadcast": LABEL}), entities=entities,
                      labelled_devices=["pe"])
    devs = mod.run(mod.broadcast_targets, hass, {})["data"]["devices"]
    assert [d["entity_id"] for d in devs] == ["assist_satellite.pe"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
