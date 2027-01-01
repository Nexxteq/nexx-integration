"""Tests for /api/nexx_remote_access/* (card #37): admin-only forwarding to the
Nexx Remote Access add-on, found through Supervisor discovery."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    http = sys.modules.get("homeassistant.components.http")
    if http is None or not hasattr(http, "HomeAssistantView"):
        for name in ("homeassistant", "homeassistant.components", "homeassistant.helpers"):
            m = sys.modules.setdefault(name, types.ModuleType(name))
            m.__path__ = []
        http = sys.modules.setdefault("homeassistant.components.http", types.ModuleType("homeassistant.components.http"))
        http.HomeAssistantView = type("HomeAssistantView", (), {"requires_auth": True})
    ac = sys.modules.setdefault("homeassistant.helpers.aiohttp_client", types.ModuleType("homeassistant.helpers.aiohttp_client"))
    ac.async_get_clientsession = lambda hass: hass._session
    pkg = types.ModuleType("_nxra")
    pkg.__path__ = [str(REPO)]
    sys.modules["_nxra"] = pkg
    for name, path in (("_nxra.const", REPO / "const.py"),):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    core = types.ModuleType("_nxra.core")
    core.__path__ = [str(REPO / "core")]
    sys.modules["_nxra.core"] = core
    spec = importlib.util.spec_from_file_location("_nxra.core.remote_access", REPO / "core" / "remote_access.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_nxra.core.remote_access"] = mod
    spec.loader.exec_module(mod)
    return mod


ra = _load()
DOMAIN = sys.modules["_nxra.const"].DOMAIN
CFG = {"kind": "remote_access", "host": "abc-nexx-remote-access", "port": 8100, "secret": "s" * 40, "addon": "Nexx Remote Access"}


# --- discovery -----------------------------------------------------------------------------------

def test_parse_discovery_accepts_only_remote_access_messages():
    assert ra.parse_discovery(CFG) == {"host": "abc-nexx-remote-access", "port": 8100, "secret": "s" * 40}
    assert ra.parse_discovery({**CFG, "secret": "short"}) is None
    assert ra.parse_discovery({**CFG, "kind": "other"}) is None
    assert ra.parse_discovery({"kind": "remote_access", "host": "h"}) is None
    assert ra.parse_discovery({**CFG, "port": "8100"}) is None
    assert ra.parse_discovery({**CFG, "host": "evil.example/x"}) is None


SLUG = "50186299_nexx_remote_access"


def test_store_discovery_keeps_other_domain_data():
    hass = types.SimpleNamespace(data={DOMAIN: {"nexx_api_url": "u"}})
    assert ra.store_discovery(hass, CFG, SLUG) is True
    assert hass.data[DOMAIN]["remote_access"]["host"] == "abc-nexx-remote-access"
    assert hass.data[DOMAIN]["remote_access"]["slug"] == SLUG
    assert hass.data[DOMAIN]["nexx_api_url"] == "u"
    assert ra.store_discovery(hass, {"kind": "x"}, SLUG) is False


def test_store_discovery_only_from_the_remote_access_addon():
    for slug in ("local_nexx_remote_access", "nexx_remote_access", SLUG):
        assert ra.store_discovery(types.SimpleNamespace(data={}), CFG, slug) is True, slug
    for slug in (None, "", "core_mosquitto", "nexx_remote_access_evil", "x_nexx_remote_accessx", "a b_nexx_remote_access"):
        assert ra.store_discovery(types.SimpleNamespace(data={}), CFG, slug) is False, slug


def test_store_discovery_another_slug_never_overwrites():
    hass = types.SimpleNamespace(data={})
    assert ra.store_discovery(hass, CFG, SLUG) is True
    other = {**CFG, "host": "evil-host", "secret": "e" * 40}
    assert ra.store_discovery(hass, other, "local_nexx_remote_access") is False
    assert hass.data[DOMAIN]["remote_access"]["host"] == "abc-nexx-remote-access"
    # The same add-on may update itself (new secret after a restart or a claim).
    rotated = {**CFG, "secret": "r" * 40}
    assert ra.store_discovery(hass, rotated, SLUG) is True
    assert hass.data[DOMAIN]["remote_access"]["secret"] == "r" * 40


# --- routing ------------------------------------------------------------------------------------

def test_route_allows_only_the_four_calls():
    assert ra.route("GET", "requests") == "/api/requests"
    assert ra.route("POST", "requests/req_abc-1/accept") == "/api/requests/req_abc-1/accept"
    assert ra.route("POST", "requests/req_abc-1/deny") == "/api/requests/req_abc-1/deny"
    assert ra.route("POST", "revoke") == "/api/revoke"
    for method, path in [("POST", "requests"), ("GET", "revoke"), ("POST", "requests/../x/accept"),
                         ("POST", "requests/req_1/accept/x"), ("DELETE", "requests"), ("GET", ""),
                         ("GET", "requests\n"), ("POST", "revoke\n"), ("POST", "requests/req_1/deny\n")]:
        assert ra.route(method, path) is None, (method, path)


# --- view ---------------------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, status=200, body=b'{"ok":true}', error=None):
        self.calls, self.status, self.body, self.error = [], status, body, error

    def request(self, method, url, **kw):
        if self.error:
            raise self.error
        self.calls.append((method, url, kw))
        return _Resp(self.status, self.body)


def _hass(session, configured=True):
    data = {DOMAIN: {"remote_access": {"host": "abc-nexx-remote-access", "port": 8100, "secret": "s3cret"}}} if configured else {}
    return types.SimpleNamespace(data=data, _session=session)


def _req(method, path, user):
    r = make_mocked_request(method, f"/api/nexx_remote_access/{path}", match_info={"path": path})
    r["hass_user"] = user
    return r


ADMIN = types.SimpleNamespace(id="u_owner", is_admin=True, name="Owner")
KID = types.SimpleNamespace(id="u_kid", is_admin=False, name="Kid")


def run(coro):
    return asyncio.run(coro)


def test_admin_accept_is_forwarded_with_user_id_and_secret():
    s = _Session()
    view = ra.RemoteAccessView(_hass(s))
    resp = run(view.post(_req("POST", "requests/req_1/accept", ADMIN), "requests/req_1/accept"))
    assert resp.status == 200
    method, url, kw = s.calls[0]
    assert (method, url) == ("POST", "http://abc-nexx-remote-access:8100/api/requests/req_1/accept")
    assert kw["headers"] == {"X-Nexx-Remote-Secret": "s3cret"}
    assert kw["json"] == {"ha_user_id": "u_owner"}


def test_get_requests_has_no_body():
    s = _Session(body=b'{"requests":[]}')
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", ADMIN), "requests"))
    assert resp.status == 200 and json.loads(resp.body) == {"requests": []}
    assert s.calls[0][2].get("json") is None


def test_non_admin_post_is_forwarded_and_the_addon_decides():
    # card #91: approvers may be regular HA users; the add-on checks the user
    s = _Session(status=204, body=b"")
    resp = run(ra.RemoteAccessView(_hass(s)).post(_req("POST", "revoke", KID), "revoke"))
    assert resp.status == 204
    assert s.calls[0][2]["json"] == {"ha_user_id": "u_kid"}


def test_get_always_says_who_asks():
    s = _Session(body=b'{"requests":[],"approvers":["Kid"]}')
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", KID), "requests"))
    assert resp.status == 200 and json.loads(resp.body)["approvers"] == ["Kid"]
    assert s.calls[0][2]["headers"] == {"X-Nexx-Remote-Secret": "s3cret", "X-Nexx-HA-User-Id": "u_kid"}


def test_non_admin_get_from_an_older_addon_is_refused():
    # an add-on older than card #91 doesn't check who asks (no "approvers" in its answer)
    s = _Session(body=b'{"requests":[],"admins":["Owner"]}')
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", KID), "requests"))
    assert resp.status == 403 and json.loads(resp.body) == {"error": "not_admin"}
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", ADMIN), "requests"))
    assert resp.status == 200


def test_non_admin_refusal_from_the_addon_passes_through():
    s = _Session(status=403, body=b'{"error":"not_admin"}')
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", KID), "requests"))
    assert resp.status == 403 and json.loads(resp.body) == {"error": "not_admin"}


def test_unknown_route_404_and_not_installed_503():
    s = _Session()
    view = ra.RemoteAccessView(_hass(s))
    assert run(view.post(_req("POST", "requests", ADMIN), "requests")).status == 404
    resp = run(ra.RemoteAccessView(_hass(s, configured=False)).get(_req("GET", "requests", ADMIN), "requests"))
    assert resp.status == 503 and json.loads(resp.body) == {"error": "remote_access_not_installed"}


def test_addon_errors_pass_through_and_unreachable_is_502():
    s = _Session(status=409, body=b'{"error":"already_answered"}')
    resp = run(ra.RemoteAccessView(_hass(s)).post(_req("POST", "requests/req_1/deny", ADMIN), "requests/req_1/deny"))
    assert resp.status == 409 and json.loads(resp.body) == {"error": "already_answered"}
    import aiohttp
    s = _Session(error=aiohttp.ClientConnectionError())
    resp = run(ra.RemoteAccessView(_hass(s)).get(_req("GET", "requests", ADMIN), "requests"))
    assert resp.status == 502 and json.loads(resp.body) == {"error": "remote_access_unreachable"}


def test_204_from_addon_is_kept():
    s = _Session(status=204, body=b"")
    resp = run(ra.RemoteAccessView(_hass(s)).post(_req("POST", "revoke", ADMIN), "revoke"))
    assert resp.status == 204
