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
        self.released = False
        self.closed = False

    def release(self):
        self.released = True

    def close(self):
        self.closed = True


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


class _RecordingWriter:
    """Captures everything the view streams back to the client."""

    def __init__(self):
        self.body = b""
        self.length = None

    async def write_headers(self, status_line, headers):
        pass

    def send_headers(self):
        pass

    def enable_chunking(self):
        pass

    def enable_compression(self, *_a, **_k):
        pass

    async def write(self, data, *_a, **_k):
        self.body += bytes(data)

    async def write_eof(self, data=b""):
        self.body += bytes(data)

    @property
    def output_size(self):
        return len(self.body)


def _mk_request(method, target, headers=None, match_path="", body=b"", writer=None):
    """Build a mocked aiohttp request, optionally with a readable body."""
    payload = None
    if body:
        protocol = types.SimpleNamespace(
            _reading_paused=False,
            resume_reading=lambda *a, **k: None,
            pause_reading=lambda *a, **k: None,
        )
        payload = aiohttp.streams.StreamReader(
            protocol=protocol,
            limit=2 ** 16,
            loop=asyncio.get_event_loop(),
        )
        payload.feed_data(body)
        payload.feed_eof()
    kwargs = {"headers": headers or {}, "match_info": {"path": match_path}}
    if payload is not None:
        kwargs["payload"] = payload
    req = make_mocked_request(method, target, **kwargs)
    if writer is not None:
        req._payload_writer = writer
    return req


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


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


def test_proxy_returns_upstream_status_and_body_and_forwards_call():
    upstream = _FakeUpstreamResponse(status=201, chunks=(b"{\"id\":", b"1}"))
    session = _RecordingSession(response=upstream)
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")
    writer = _RecordingWriter()

    async def run():
        req = _mk_request(
            "GET",
            "/api/nexx_api/api/scenes?x=1",
            headers={"Authorization": "Bearer t"},
            match_path="api/scenes",
            writer=writer,
        )
        return await view._proxy(req)

    resp = _run(run())

    # Status and body both reach the client.
    assert resp.status == 201
    assert writer.body == b"{\"id\":1}"
    # Upstream was released (clean completion), not closed.
    assert upstream.released is True
    assert upstream.closed is False

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://eba3886d-nexx-api:3000/api/scenes"
    assert call["params"] == "x=1"
    assert call["headers"]["Authorization"] == "Bearer t"
    assert call["allow_redirects"] is False
    # GET with no body must not stream a chunked empty body.
    assert call["data"] is None


def test_proxy_streams_request_body_for_post():
    session = _RecordingSession(response=_FakeUpstreamResponse())
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")

    async def run():
        req = _mk_request(
            "POST",
            "/api/nexx_api/api/scenes",
            headers={"Authorization": "Bearer t", "Content-Type": "application/json"},
            match_path="api/scenes",
            body=b"{\"name\":\"hall\"}",
            writer=_RecordingWriter(),
        )
        await view._proxy(req)
        # Drain the forwarded body stream to confirm it carries the payload.
        data = session.calls[0]["data"]
        assert data is not None
        return b"".join([chunk async for chunk in data])

    forwarded = _run(run())
    assert forwarded == b"{\"name\":\"hall\"}"


def test_proxy_forwards_response_headers_but_drops_framing():
    upstream = _FakeUpstreamResponse(
        status=200,
        headers={
            "Content-Type": "application/json",
            "Location": "/api/scenes/1",
            "ETag": "\"abc\"",
            "Content-Encoding": "gzip",
            "Content-Length": "999",
            "Connection": "keep-alive",
        },
        chunks=(b"{}",),
    )
    session = _RecordingSession(response=upstream)
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")

    async def run():
        req = _mk_request(
            "GET",
            "/api/nexx_api/api/scenes/1",
            headers={"Authorization": "Bearer t"},
            match_path="api/scenes/1",
            writer=_RecordingWriter(),
        )
        return await view._proxy(req)

    resp = _run(run())

    assert resp.status == 200
    # Useful end-to-end headers forwarded.
    assert resp.headers.get("Location") == "/api/scenes/1"
    assert resp.headers.get("ETag") == "\"abc\""
    assert resp.headers.get("Content-Type") == "application/json"
    # Framing headers aiohttp recomputes for the decoded body must be dropped.
    assert "Content-Encoding" not in resp.headers
    # StreamResponse sets its own Content-Length/Transfer-Encoding; the
    # upstream's stale value of 999 must never be carried over.
    assert resp.headers.get("Content-Length") != "999"
    # Hop-by-hop dropped.
    assert "Connection" not in resp.headers


def test_proxy_proxies_patch():
    session = _RecordingSession(response=_FakeUpstreamResponse(status=200))
    view = api_proxy.NexxApiProxyView(_FakeHass(session), "http://eba3886d-nexx-api:3000")

    async def run():
        req = _mk_request(
            "PATCH",
            "/api/nexx_api/api/scenes/1",
            headers={"Authorization": "Bearer t", "Content-Type": "application/json"},
            match_path="api/scenes/1",
            body=b"{\"on\":true}",
            writer=_RecordingWriter(),
        )
        # Drive through the public verb handler, not _proxy directly.
        return await view.patch(req, "api/scenes/1")

    resp = _run(run())
    assert resp.status == 200
    assert session.calls[0]["method"] == "PATCH"
    assert session.calls[0]["data"] is not None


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
