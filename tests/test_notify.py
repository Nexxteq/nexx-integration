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
    out = asyncio.run(notify.post_send(s, "http://api:3000/", "tok", {"title": "T"}))
    assert out == {"sent": True, "success": 1}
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


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
