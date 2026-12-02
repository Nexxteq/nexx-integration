"""Tests for the /api/nexx_api reverse-proxy view."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import aiohttp
from aiohttp.test_utils import make_mocked_request

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _install_ha_stubs() -> None:
    http = types.ModuleType("homeassistant.components.http")

    class HomeAssistantView:
        requires_auth = True

    http.HomeAssistantView = HomeAssistantView

    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: hass._session

    mods = {
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": types.ModuleType("homeassistant.components"),
        "homeassistant.components.http": http,
        "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": aiohttp_client,
        "homeassistant.core": types.ModuleType("homeassistant.core"),
    }
    mods["homeassistant"].__path__ = []
    mods["homeassistant.components"].__path__ = []
    mods["homeassistant.helpers"].__path__ = []
    mods["homeassistant.core"].HomeAssistant = type("HomeAssistant", (), {})
    # Provide `callback` too: these stubs are registered process-wide and other
    # test modules reuse whatever `homeassistant.core` is already in sys.modules
    # (via setdefault), so an incomplete core stub would break their imports.
    mods["homeassistant.core"].callback = lambda fn: fn
    for name, mod in mods.items():
        sys.modules.setdefault(name, mod)


def _load_module():
    pkg = types.ModuleType("_nxp")
    pkg.__path__ = [str(REPO)]
    sys.modules["_nxp"] = pkg
    const_spec = importlib.util.spec_from_file_location("_nxp.const", REPO / "const.py")
    const_mod = importlib.util.module_from_spec(const_spec)
    sys.modules["_nxp.const"] = const_mod
    const_spec.loader.exec_module(const_mod)
    core_pkg = types.ModuleType("_nxp.core")
    core_pkg.__path__ = [str(REPO / "core")]
    sys.modules["_nxp.core"] = core_pkg
    spec = importlib.util.spec_from_file_location("_nxp.core.api_proxy", REPO / "core" / "api_proxy.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_nxp.core.api_proxy"] = mod
    spec.loader.exec_module(mod)
    return mod


_install_ha_stubs()
api_proxy = _load_module()


class _FakeUpstreamContent:
    def __init__(self, chunks):
        self._chunks = chunks

    async def iter_chunked(self, _n):
        for chunk in self._chunks:
            yield chunk


class _FakeUpstreamResponse:
    def __init__(self, status=200, headers=None, chunks=(b"ok",)):
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}
        self.content = _FakeUpstreamContent(list(chunks))

    def release(self):  # pragma: no cover - defensive
        pass


class _RecordingSession:
    """Captures the outbound call and returns a canned upstream response."""

    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error
        self.calls = []

    async def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        return self._response


class _FakeHass:
    def __init__(self, session):
        self._session = session


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_build_upstream_call_forwards_method_path_query_and_auth():
    session = _RecordingSession(response=_FakeUpstreamResponse())
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000/")
    req = make_mocked_request(
        "POST",
        "/api/nexx_api/api/scenes?limit=5&room=hall",
        headers={
            "Authorization": "Bearer tok-123",
            "Content-Type": "application/json",
            "Host": "jarvis.nexxteq.com",
            "Transfer-Encoding": "chunked",
            "Connection": "keep-alive",
        },
        match_info={"path": "api/scenes"},
    )

    method, url, headers, params = view._build_upstream_call(req)

    assert method == "POST"
    # rstrip on base + appended captured path only.
    assert url == "http://eba3886d-nexx-api:3000/api/scenes"
    assert params == "limit=5&room=hall"
    # End-to-end headers preserved verbatim.
    assert headers["Authorization"] == "Bearer tok-123"
    assert headers["Content-Type"] == "application/json"
    # Hop-by-hop / host headers stripped.
    assert "Host" not in headers
    assert "Transfer-Encoding" not in headers
    assert "Connection" not in headers


def test_proxy_returns_upstream_status_and_forwards_call():
    session = _RecordingSession(
        response=_FakeUpstreamResponse(status=201, chunks=(b"{}",))
    )
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")
    req = make_mocked_request(
        "GET",
        "/api/nexx_api/api/scenes?x=1",
        headers={"Authorization": "Bearer t"},
        match_info={"path": "api/scenes"},
    )

    resp = _run(view._proxy(req))

    assert resp.status == 201
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://eba3886d-nexx-api:3000/api/scenes"
    assert call["params"] == "x=1"
    assert call["headers"]["Authorization"] == "Bearer t"
    assert call["allow_redirects"] is False


def test_proxy_returns_502_on_upstream_connection_error():
    session = _RecordingSession(error=aiohttp.ClientError("boom"))
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")
    req = make_mocked_request(
        "GET",
        "/api/nexx_api/api/scenes",
        headers={"Authorization": "Bearer t"},
        match_info={"path": "api/scenes"},
    )

    resp = _run(view._proxy(req))

    assert resp.status == 502
    # No internal URL leaked in the error body.
    assert b"nexx-api" not in resp.body
