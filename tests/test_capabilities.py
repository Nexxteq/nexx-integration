"""GET /api/hga/capabilities: tells the app whether the chat can answer.

Loads core/addon_client.py and core/capabilities_view.py by path (the repo's
flat layout + HA-dependent core/__init__.py break normal imports in this
venv). Runnable directly:

    ../nexx-integration/.venv/bin/python tests/test_capabilities.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path

import aiohttp

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
_STUBBED = ("homeassistant", "homeassistant.components", "homeassistant.components.http")
_MISSING = object()
_saved_modules: dict = {}
_saved_logging_disable = 0


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Response:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body


class _Session:
    """Stands in for aiohttp.ClientSession; records the GET it receives."""

    def __init__(self, status=200, body=None, error=None):
        self._answer = (status, body)
        self._error = error
        self.last_url = None
        self.last_timeout = None

    def get(self, url, timeout=None):
        self.last_url = url
        self.last_timeout = timeout
        if self._error is not None:
            raise self._error
        return _Response(*self._answer)


def _client_with(session):
    client = _load("addon_client", "core/addon_client.py").AddonClient("http://addon:5001")

    async def _get_session():
        return session

    client._get_session = _get_session
    return client


def _chat_available(status, body):
    return asyncio.run(_client_with(_Session(status, body)).chat_available())


def _chat_available_raising(error):
    return asyncio.run(_client_with(_Session(error=error)).chat_available())


def _view_class():
    http = types.ModuleType("homeassistant.components.http")
    http.HomeAssistantView = type("HomeAssistantView", (), {})
    for name in ("homeassistant", "homeassistant.components"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["homeassistant.components.http"] = http
    return _load("capabilities_view", "core/capabilities_view.py").HGACapabilitiesView


View = None  # set by setup_module, so importing this file changes nothing global


def setup_module(module=None):
    """Pytest calls this before the tests; the script path below calls it too.

    The stubs and the log silencing are global, so teardown_module undoes them.
    """
    global View, _saved_logging_disable
    _saved_modules.update({name: sys.modules.get(name, _MISSING) for name in _STUBBED})
    _saved_logging_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # the failure cases below log warnings on purpose
    View = _view_class()


def teardown_module(module=None):
    logging.disable(_saved_logging_disable)
    for name, old in _saved_modules.items():
        if old is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old
    _saved_modules.clear()


_DOMAIN = "nexx_integration"


def _entry(value):
    class _Addon:
        async def chat_available(self):
            return value

    return types.SimpleNamespace(runtime_data=types.SimpleNamespace(addon_client=_Addon()))


def _hass(*entries):
    def async_entries(domain):
        assert domain == _DOMAIN
        return list(entries)

    return types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=async_entries))


def view_with(value):
    return View(_hass(_entry(value)), _DOMAIN)


def _answer(view):
    resp = asyncio.run(view.get(None))
    assert resp.status == 200
    return json.loads(resp.text)


def test_uses_chat_available_when_the_addon_sends_it():
    assert _chat_available(200, {"status": "ok", "models_initialized": True, "chat_available": False}) is False
    assert _chat_available(200, {"status": "ok", "models_initialized": False, "chat_available": True}) is True


def test_older_addon_falls_back_to_models_initialized():
    assert _chat_available(200, {"status": "ok", "models_initialized": True}) is True
    assert _chat_available(200, {"status": "ok", "models_initialized": False}) is False


def test_no_usable_answer_is_none():
    assert _chat_available(500, {}) is None
    assert _chat_available(200, {"status": "ok"}) is None
    assert _chat_available(200, {"chat_available": "yes"}) is None
    assert _chat_available(200, ["not", "a", "dict"]) is None
    assert _chat_available_raising(aiohttp.ClientError()) is None
    assert _chat_available_raising(asyncio.TimeoutError()) is None


def test_a_present_chat_available_that_is_not_a_boolean_is_none():
    assert _chat_available(200, {"chat_available": None, "models_initialized": True}) is None
    assert _chat_available(200, {"chat_available": "yes", "models_initialized": True}) is None


def test_the_call_has_its_own_5s_timeout():
    session = _Session(200, {"chat_available": True})
    asyncio.run(_client_with(session).chat_available())
    assert session.last_url == "http://addon:5001/api/health"
    assert session.last_timeout.total == 5


def test_view_passes_the_value_on():
    for value in (True, False, None):
        assert _answer(view_with(value)) == {"chat_available": value}


def test_view_follows_the_client_after_a_reload():
    entry = _entry(True)
    view = View(_hass(entry), _DOMAIN)
    assert _answer(view) == {"chat_available": True}
    entry.runtime_data = _entry(False).runtime_data
    assert _answer(view) == {"chat_available": False}


def test_view_with_no_client_yet_says_null():
    assert _answer(View(_hass(), _DOMAIN)) == {"chat_available": None}
    assert _answer(View(_hass(types.SimpleNamespace()), _DOMAIN)) == {"chat_available": None}


def test_view_requires_login_but_not_admin():
    assert View.requires_auth is True
    assert View.url == "/api/hga/capabilities"
    assert View.name == "api:hga:capabilities"
    assert "is_admin" not in (REPO / "core" / "capabilities_view.py").read_text()


def test_view_is_registered_in_setup():
    # Registered via the once-per-process guard (_register_once) so a reload
    # does not re-register and crash HA's global aiohttp router.
    assert "_register_once(HGACapabilitiesView(hass, DOMAIN))" in (REPO / "__init__.py").read_text()


if __name__ == "__main__":
    setup_module()
    try:
        test_uses_chat_available_when_the_addon_sends_it()
        test_older_addon_falls_back_to_models_initialized()
        test_no_usable_answer_is_none()
        test_a_present_chat_available_that_is_not_a_boolean_is_none()
        test_the_call_has_its_own_5s_timeout()
        test_view_passes_the_value_on()
        test_view_follows_the_client_after_a_reload()
        test_view_with_no_client_yet_says_null()
        test_view_requires_login_but_not_admin()
        test_view_is_registered_in_setup()
    finally:
        teardown_module()
    print("ok")
