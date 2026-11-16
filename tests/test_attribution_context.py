"""Chat, voice and service calls carry the authenticated HA user's Context."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from types import SimpleNamespace
from unittest import mock

import ha_stubs
import phase0_stubs

import pytest

# Stubs are installed lazily (first fixture use), not at import: collecting
# this file first would otherwise leave stubs that test_config_flow_no_deadlock
# (which uses setdefault) would then pick up instead of its own.
_ENV = SimpleNamespace()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    ha_stubs.install()
    phase0_stubs.install()
    from core import ha_primitives
    from homeassistant.components.http import HomeAssistantView
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    _ENV.ha_primitives, _ENV.Context, _ENV.llm = ha_primitives, Context, llm
    _ENV.sentinel = _ENV.Context(user_id="user-1")
    monkeypatch.setattr(
        HomeAssistantView, "context", lambda self, request: _ENV.sentinel, raising=False
    )


@pytest.fixture
def root():
    return ha_stubs.load_root_package()


class _Request(dict):
    def __init__(self, body=None, **kw):
        super().__init__(**kw)
        self._body = body or {}
        self.headers = {}

    async def json(self):
        return self._body


def _hass():
    return SimpleNamespace(
        config=SimpleNamespace(language="en"),
        services=SimpleNamespace(async_call=mock.AsyncMock()),
    )


def test_call_service_forwards_context():
    hass = _hass()
    ctx = _ENV.Context(user_id="u")
    result = asyncio.run(
        _ENV.ha_primitives.call_service(
            hass,
            {"domain": "light", "service": "turn_on", "service_data": {"entity_id": "light.a"}},
            "",
            context=ctx,
        )
    )
    assert result["success"] is True
    hass.services.async_call.assert_awaited_once_with(
        "light", "turn_on", {"entity_id": "light.a"}, blocking=True, context=ctx
    )


def _dispatch(root, monkeypatch, tool_name, registered_ctx=None, register=True):
    hass = _hass()
    llm_apis = {}
    if register:
        llm_apis["conv"] = SimpleNamespace(
            llm_context=SimpleNamespace(context=registered_ctx)
        )
    runtime = SimpleNamespace(
        get_llm_api=llm_apis.get, get_ha_token=lambda cid: "tok"
    )
    view = root.HGAToolCallbackView(hass, runtime)
    monkeypatch.setattr(root, "_is_privileged", lambda request: True)
    spy_call = mock.AsyncMock(return_value={"success": True})
    spy_get = mock.AsyncMock(return_value={"success": True})
    monkeypatch.setattr(root, "call_service", spy_call)
    monkeypatch.setattr(root, "get_states", spy_get)
    request = _Request({"tool_name": tool_name, "tool_args": {"a": 1}})
    asyncio.run(view.post(request, "conv"))
    return hass, spy_call, spy_get


def test_dispatch_passes_registered_context_to_call_service(root, monkeypatch):
    ctx = _ENV.Context(user_id="u2")
    hass, spy_call, _ = _dispatch(root, monkeypatch, "_call_service", ctx)
    spy_call.assert_awaited_once_with(hass, {"a": 1}, "tok", context=ctx)


def test_unregistered_conversation_gets_no_context(root, monkeypatch):
    hass, spy_call, _ = _dispatch(
        root, monkeypatch, "_call_service", register=False
    )
    spy_call.assert_awaited_once_with(hass, {"a": 1}, "tok", context=None)


def test_other_primitives_get_no_context_kwarg(root, monkeypatch):
    hass, _, spy_get = _dispatch(
        root, monkeypatch, "_get_states", _ENV.Context(user_id="u")
    )
    spy_get.assert_awaited_once_with(hass, {"a": 1}, "tok")


def _capture_llm(monkeypatch):
    captured = []

    def make_ctx(**kw):
        return SimpleNamespace(**kw)

    async def fake_get_api(hass, name, llm_context):
        captured.append(llm_context)
        return SimpleNamespace(tools=[], api_prompt="", custom_serializer=None)

    monkeypatch.setattr(_ENV.llm, "LLMContext", make_ctx, raising=False)
    monkeypatch.setattr(_ENV.llm, "async_get_api", fake_get_api, raising=False)
    return captured


def test_chat_view_uses_authenticated_context(root, monkeypatch):
    captured = _capture_llm(monkeypatch)
    addon = SimpleNamespace(conversation=mock.AsyncMock(return_value="hello"))
    runtime = SimpleNamespace(
        addon_client=addon,
        register_llm_api=lambda *a: None,
        unregister_llm_api=lambda *a: None,
        pop_native_exchanges=lambda cid: None,
    )
    monkeypatch.setattr(root, "enrich_api_prompt", lambda hass, p: p, raising=False)
    view = root.HGAChatView(_hass(), runtime)
    request = _Request({"text": "hi"})
    resp = asyncio.run(view.post(request))
    assert resp.status == 200
    assert len(captured) == 1
    assert captured[0].context is _ENV.sentinel


def _load_voice(monkeypatch):
    root = ha_stubs.load_root_package()
    livekit = SimpleNamespace(api=mock.MagicMock())
    monkeypatch.setitem(sys.modules, "livekit", livekit)
    monkeypatch.setitem(sys.modules, "livekit.api", livekit.api)
    name = f"{root.__name__}.core.voice_real"
    spec = importlib.util.spec_from_file_location(
        name, ha_stubs.REPO / "core" / "voice_session.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def test_voice_view_uses_authenticated_context(monkeypatch):
    voice = _load_voice(monkeypatch)
    captured = _capture_llm(monkeypatch)
    runtime = SimpleNamespace(
        store_ha_token=lambda *a: None,
        register_llm_api=lambda *a: None,
        unregister_llm_api=lambda *a: None,
        forget_ha_token=lambda *a: None,
    )
    view = voice.HGAVoiceSessionView(
        _hass(), runtime, "wss://lk", "key", "secret", "iid", "isecret"
    )
    request = _Request({})
    asyncio.run(view.post(request))
    assert len(captured) == 1
    assert captured[0].context is _ENV.sentinel
