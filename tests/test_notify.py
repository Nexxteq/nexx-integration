"""core/notify.py: body for nexx-api, POST, and the system-user token.

Loaded by path (HA isn't installed in this venv). Run:
    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_notify.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import types
from pathlib import Path

import aiohttp
import pytest

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load():
    spec = importlib.util.spec_from_file_location("nexx_notify", REPO / "core" / "notify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


notify = _load()


# ---- build_send_body ------------------------------------------------------

def test_body_minimal():
    assert notify.build_send_body({"title": "T", "message": "M"}) == {
        "title": "T", "body": "M", "critical": False,
    }


def test_body_full():
    body = notify.build_send_body({
        "title": "T", "message": "M", "critical": True,
        "user_ids": ["u1", "", "u2"], "data": {"route": "/rooms", "n": 3},
    })
    assert body == {
        "title": "T", "body": "M", "critical": True,
        "userIds": ["u1", "u2"], "data": {"route": "/rooms", "n": "3"},
    }


def test_body_drops_empty_lists():
    body = notify.build_send_body({"title": "T", "message": "M", "user_ids": [], "data": {}})
    assert "userIds" not in body and "data" not in body


# ---- post_send --------------------------------------------------------------

class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body

    async def text(self):
        return str(self._body)


class _Session:
    def __init__(self, status=200, body=None, error=None):
        self.status, self.body, self.error = status, body or {}, error
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.error:
            raise self.error
        return _Resp(self.status, self.body)


def test_post_send_ok():
    s = _Session(body={"sent": True, "success": 1})
    assert asyncio.run(notify.post_send(s, "http://api:3000/", "tok", {"title": "T"})) is None
    assert s.calls[0]["url"] == "http://api:3000/api/notifications/send"
    assert s.calls[0]["headers"] == {"Authorization": "Bearer tok"}
    assert s.calls[0]["json"] == {"title": "T"}


def test_post_send_http_error():
    s = _Session(status=503, body={"message": "Push relay unavailable"})
    with pytest.raises(notify.NotifyError, match="HTTP 503"):
        asyncio.run(notify.post_send(s, "http://api:3000", "tok", {}))


def test_post_send_connection_error():
    s = _Session(error=aiohttp.ClientConnectionError("refused"))
    with pytest.raises(notify.NotifyError, match="Could not reach"):
        asyncio.run(notify.post_send(s, "http://api:3000", "tok", {}))


def test_post_send_timeout():
    s = _Session(error=asyncio.TimeoutError())
    with pytest.raises(notify.NotifyError, match="did not answer in time"):
        asyncio.run(notify.post_send(s, "http://api:3000", "tok", {}))


def test_post_send_2xx_with_non_json_body_is_success():
    s = _Session(body="not json")  # the body is never parsed
    asyncio.run(notify.post_send(s, "http://api:3000", "tok", {}))


# ---- get_access_token ---------------------------------------------------------

class _Auth:
    def __init__(self, users):
        self.users = users
        self.created_users = []
        self.created_refresh = []

    async def async_get_users(self):
        return list(self.users)

    async def async_create_system_user(self, name, group_ids=None):
        u = types.SimpleNamespace(name=name, system_generated=True, refresh_tokens={}, groups=group_ids)
        self.created_users.append(u)
        self.users.append(u)
        return u

    async def async_create_refresh_token(self, user):
        rt = types.SimpleNamespace(id="rt1", user=user)
        user.refresh_tokens[rt.id] = rt
        self.created_refresh.append(rt)
        return rt

    def async_create_access_token(self, refresh_token):
        return f"access-for-{refresh_token.id}"


def test_token_creates_admin_system_user_once():
    auth = _Auth([types.SimpleNamespace(name="Nexx Integration", system_generated=False, refresh_tokens={})])
    hass = types.SimpleNamespace(auth=auth)
    assert asyncio.run(notify.get_access_token(hass)) == "access-for-rt1"
    assert len(auth.created_users) == 1  # a normal user with the same name doesn't count
    assert auth.created_users[0].groups == ["system-admin"]
    # second call reuses the user and its refresh token
    assert asyncio.run(notify.get_access_token(hass)) == "access-for-rt1"
    assert len(auth.created_users) == 1 and len(auth.created_refresh) == 1


def test_token_existing_user_with_refresh_token_creates_nothing():
    rt = types.SimpleNamespace(id="x")
    user = types.SimpleNamespace(name="Nexx Integration", system_generated=True, refresh_tokens={"x": rt})
    auth = _Auth([user])
    hass = types.SimpleNamespace(auth=auth)
    assert asyncio.run(notify.get_access_token(hass)) == "access-for-x"
    assert auth.created_users == [] and auth.created_refresh == []


def test_token_concurrent_first_calls_create_one_user_and_one_refresh_token():
    class _SlowAuth(_Auth):
        async def async_get_users(self):
            await asyncio.sleep(0)
            return list(self.users)

        async def async_create_system_user(self, name, group_ids=None):
            await asyncio.sleep(0)
            return await super().async_create_system_user(name, group_ids)

        async def async_create_refresh_token(self, user):
            await asyncio.sleep(0)
            return await super().async_create_refresh_token(user)

    auth = _SlowAuth([])
    hass = types.SimpleNamespace(auth=auth)

    async def run():
        return await asyncio.gather(notify.get_access_token(hass), notify.get_access_token(hass))

    assert asyncio.run(run()) == ["access-for-rt1", "access-for-rt1"]
    assert len(auth.created_users) == 1 and len(auth.created_refresh) == 1


# ---- notify_action (action registration and error mapping) -----------------

def _load_action():
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    import ha_stubs

    ha_stubs.install()

    def _mod(name, **attrs):
        m = sys.modules.get(name) or types.ModuleType(name)
        m.__dict__.setdefault("__path__", [])
        for k, v in attrs.items():
            if not hasattr(m, k):
                setattr(m, k, v)
        sys.modules[name] = m
        return m

    _mod("homeassistant.core", ServiceCall=type("ServiceCall", (), {}))
    _mod("homeassistant.helpers.aiohttp_client", async_get_clientsession=lambda hass: "session")
    cv = _mod(
        "homeassistant.helpers.config_validation",
        string=lambda v: str(v),
        boolean=lambda v: bool(v),
        ensure_list=lambda v: v if isinstance(v, list) else [v],
    )
    sys.modules["homeassistant.helpers"].config_validation = cv

    name = "nx_notify_action_pkg"
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(REPO)]
    sys.modules[name] = pkg
    core = types.ModuleType(f"{name}.core")
    core.__path__ = [str(REPO / "core")]
    sys.modules[core.__name__] = core
    spec = importlib.util.spec_from_file_location(
        f"{name}.notify_action", REPO / "notify_action.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _register(mod):
    registered = {}
    services = types.SimpleNamespace(
        async_register=lambda domain, name, handler, schema=None: registered.update(
            handler=handler, schema=schema
        ),
        async_remove=lambda *a: None,
    )
    hass = types.SimpleNamespace(services=services, data={})
    entry = types.SimpleNamespace(async_on_unload=lambda fn: None)
    mod.setup_notify_action(hass, entry)
    return hass, registered


def test_action_notify_error_becomes_homeassistant_error(monkeypatch):
    mod = _load_action()
    hass, reg = _register(mod)

    async def token(_hass):
        return "tok"

    async def boom(*a, **k):
        raise mod.NotifyError("down")

    monkeypatch.setattr(mod, "get_access_token", token)
    monkeypatch.setattr(mod, "post_send", boom)
    monkeypatch.setattr(mod, "async_get_clientsession", lambda _hass: "session")
    call = types.SimpleNamespace(data={"title": "T", "message": "M"})
    with pytest.raises(mod.HomeAssistantError, match="down"):
        asyncio.run(reg["handler"](call))


def test_action_schema_requires_title():
    import voluptuous as vol

    mod = _load_action()
    _, reg = _register(mod)
    with pytest.raises(vol.Invalid):
        reg["schema"]({"message": "M"})
    assert reg["schema"]({"title": "T", "message": "M"})["critical"] is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
