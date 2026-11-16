"""_process_intent runs HA's built-in agent as the conversation's user."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import ha_stubs
import phase0_stubs

import pytest

_ENV = SimpleNamespace()
_MARKERS = ("Tool execution failed", "Failed to create LLM context")


@pytest.fixture(autouse=True)
def _env():
    ha_stubs.install()
    phase0_stubs.install()
    from core import ha_primitives
    from homeassistant.components import conversation
    from homeassistant.core import Context

    _ENV.prim, _ENV.conversation, _ENV.Context = ha_primitives, conversation, Context


@pytest.fixture
def root():
    return ha_stubs.load_root_package()


def _hass():
    return SimpleNamespace(config=SimpleNamespace(language="pt"))


def _converse(monkeypatch, **kw):
    spy = mock.AsyncMock(**kw)
    monkeypatch.setattr(_ENV.conversation, "async_converse", spy, raising=False)
    return spy


def _result(body):
    return SimpleNamespace(as_dict=lambda: body)


def test_runs_builtin_agent_with_context(monkeypatch):
    hass, ctx = _hass(), _ENV.Context(user_id="u")
    spy = _converse(monkeypatch, return_value=_result({"response": "ok"}))
    out = asyncio.run(
        _ENV.prim.process_intent(hass, {"text": "luz", "language": "en"}, "", context=ctx)
    )
    assert out == {"success": True, "data": {"response": "ok"}}
    spy.assert_awaited_once_with(
        hass,
        "luz",
        conversation_id=None,
        context=ctx,
        language="en",
        agent_id=_ENV.conversation.HOME_ASSISTANT_AGENT,
    )


def test_non_serialisable_values_never_fail_the_command(monkeypatch):
    import json
    from datetime import datetime, timezone

    body = {"response": {"when": datetime(2026, 11, 16, tzinfo=timezone.utc)}}
    _converse(monkeypatch, return_value=_result(body))
    out = asyncio.run(_ENV.prim.process_intent(_hass(), {"text": "luz"}, ""))
    assert out["success"] is True
    assert out["data"]["response"]["when"] == "2026-11-16T00:00:00+00:00"
    json.dumps(out)


def test_language_defaults_to_hass_config(monkeypatch):
    spy = _converse(monkeypatch, return_value=_result({}))
    asyncio.run(_ENV.prim.process_intent(_hass(), {"text": "luz"}, "", context=_ENV.Context()))
    assert spy.await_args.kwargs["language"] == "pt"


def test_no_context_uses_empty_context(monkeypatch):
    spy = _converse(monkeypatch, return_value=_result({}))
    asyncio.run(_ENV.prim.process_intent(_hass(), {"text": "luz"}, ""))
    ctx = spy.await_args.kwargs["context"]
    assert isinstance(ctx, _ENV.Context) and ctx.user_id is None


def test_missing_text(monkeypatch):
    spy = _converse(monkeypatch)
    out = asyncio.run(_ENV.prim.process_intent(_hass(), {"text": ""}, ""))
    assert out == {"success": False, "error": "text is required"}
    spy.assert_not_awaited()


def test_error_never_looks_like_old_integration(monkeypatch):
    _converse(monkeypatch, side_effect=RuntimeError("boom"))
    out = asyncio.run(_ENV.prim.process_intent(_hass(), {"text": "luz"}, ""))
    assert out["success"] is False and "boom" in out["error"]
    assert not any(m in out["error"] for m in _MARKERS)


class _Request(dict):
    def __init__(self, body):
        super().__init__()
        self._body = body
        self.headers = {}

    async def json(self):
        return self._body


def test_dispatch_routes_process_intent_with_context(root, monkeypatch):
    hass, ctx = _hass(), _ENV.Context(user_id="u2")
    runtime = SimpleNamespace(
        get_llm_api=lambda cid: SimpleNamespace(llm_context=SimpleNamespace(context=ctx)),
        get_ha_token=lambda cid: "tok",
    )
    view = root.HGAToolCallbackView(hass, runtime)
    monkeypatch.setattr(root, "_is_privileged", lambda request: True)
    spy = mock.AsyncMock(return_value={"success": True})
    monkeypatch.setattr(root, "process_intent", spy)
    asyncio.run(
        view.post(_Request({"tool_name": "_process_intent", "tool_args": {"text": "x"}}), "conv")
    )
    spy.assert_awaited_once_with(hass, {"text": "x"}, "tok", context=ctx)
