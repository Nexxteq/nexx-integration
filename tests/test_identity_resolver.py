"""Identity resolver: app token, HA context user, Speaker ID voice, nobody."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
APP = "https://app.nexxteq.com"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "core" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _request(user=None, token=None, context="ctx"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = {"hass_user": user, "hass_context": context}
    return SimpleNamespace(headers=headers, get=data.get)


def test_request_with_token():
    idm = _load("identity")
    got = idm.identity_from_request(_request(SimpleNamespace(id="u1"), "tok"))
    assert got == idm.Identity("u1", "tok", "ctx", "token")


def test_request_without_user():
    idm = _load("identity")
    got = idm.identity_from_request(_request(None, None, None))
    assert got == idm.Identity("default_user", "", None, "none")


def _rt(client_id=APP, used_minutes_ago=5, expire_at=None, token_type="normal"):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        client_id=client_id,
        token_type=token_type,
        expire_at=expire_at,
        last_used_at=now - timedelta(minutes=used_minutes_ago),
        created_at=now - timedelta(days=30),
    )


class _Auth:
    def __init__(self, users, fail=False):
        self.users, self.fail, self.minted_from = users, fail, None

    async def async_get_user(self, user_id):
        return self.users.get(user_id)

    def async_create_access_token(self, refresh_token, remote_ip=None):
        if self.fail:
            raise RuntimeError("boom")
        self.minted_from = refresh_token
        return "minted"


def _hass(tokens, active=True, fail=False):
    user = SimpleNamespace(is_active=active, refresh_tokens={str(i): t for i, t in enumerate(tokens)})
    return SimpleNamespace(auth=_Auth({"u1": user}, fail))


def _run(coro):
    return asyncio.run(coro)


def test_mint_uses_most_recent_app_login():
    idm = _load("identity")
    old, new = _rt(used_minutes_ago=60), _rt(used_minutes_ago=1)
    hass = _hass([old, new, _rt(client_id="https://home-assistant.io/iOS", used_minutes_ago=0)])
    assert _run(idm.mint_app_token(hass, "u1")) == "minted"
    assert hass.auth.minted_from is new


def test_mint_ignores_expired_and_other_clients():
    idm = _load("identity")
    hass = _hass([_rt(expire_at=time.time() - 10), _rt(client_id="other")])
    assert _run(idm.mint_app_token(hass, "u1")) == ""


def test_mint_no_user_inactive_or_error():
    idm = _load("identity")
    assert _run(idm.mint_app_token(_hass([_rt()]), "nobody")) == ""
    assert _run(idm.mint_app_token(_hass([_rt()], active=False), "u1")) == ""
    assert _run(idm.mint_app_token(_hass([_rt()], fail=True), "u1")) == ""


class _Ctx:
    def __init__(self, user_id=None, parent_id=None, id="c0"):
        self.user_id, self.parent_id, self.id = user_id, parent_id, id


def _input(user_id=None):
    return SimpleNamespace(context=_Ctx(user_id))


def _speaker(user_id):
    return lambda hass: SimpleNamespace(speaker="rui", name="Rui", user_id=user_id)


def _conv(idm, hass, user_input, get_speaker=None):
    _load("speaker")
    return _run(idm.identity_for_conversation(
        hass, user_input, get_speaker=get_speaker or (lambda h: None), make_context=_Ctx))


def test_context_user_wins_over_voice():
    idm = _load("identity")
    got = _conv(idm, _hass([_rt()]), _input("u1"), _speaker("u2"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "minted", "context")
    assert got.context.user_id == "u1" and got.context.parent_id == "c0"


def test_recognised_voice():
    idm = _load("identity")
    got = _conv(idm, _hass([_rt()]), _input(), _speaker("u1"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "minted", "voice")
    assert got.context.user_id == "u1"


def test_voice_user_without_app_login_still_identified():
    idm = _load("identity")
    got = _conv(idm, _hass([]), _input(), _speaker("u1"))
    assert (got.user_id, got.ha_token, got.source) == ("u1", "", "voice")


def test_nobody_keeps_original_context():
    idm = _load("identity")
    ui = _input()
    for getter in (lambda h: None, _speaker(None), lambda h: (_ for _ in ()).throw(RuntimeError())):
        got = _conv(idm, _hass([_rt()]), ui, getter)
        assert got == idm.Identity("default_user", "", ui.context, "none")
