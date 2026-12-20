"""core/onboarding_views.py: POST /api/nexx/onboarding/check and /register (card #55).

HA's HomeAssistantView is stubbed; the Onboarding service is faked. Run:
    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_onboarding_views.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _stub_http():
    for name in ("homeassistant", "homeassistant.components"):
        sys.modules.setdefault(name, types.ModuleType(name))
    if "homeassistant.components.http" not in sys.modules:
        http = types.ModuleType("homeassistant.components.http")
        http.HomeAssistantView = type("HomeAssistantView", (), {})
        sys.modules["homeassistant.components.http"] = http


def _load_pkg():
    _stub_http()
    pkg = types.ModuleType("nexx_obv_pkg")
    pkg.__path__ = [str(REPO / "core")]
    sys.modules["nexx_obv_pkg"] = pkg
    mods = {}
    for short in ("onboarding", "onboarding_views"):
        spec = importlib.util.spec_from_file_location(f"nexx_obv_pkg.{short}", REPO / "core" / f"{short}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        mods[short] = mod
    return mods["onboarding"], mods["onboarding_views"]


ob, views = _load_pkg()


class FakeService:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    async def check(self, body):
        self.calls.append(("check", body))
        if self.error:
            raise self.error
        return self.result

    async def register(self, body):
        self.calls.append(("register", body))
        if self.error:
            raise self.error
        return self.result


class FakeRequest:
    def __init__(self, body=None, raw=None):
        self._body, self._raw = body, raw

    async def json(self):
        if self._raw is not None:
            return json.loads(self._raw)
        return self._body


def _hass(service):
    data = {"nexx_integration": {"onboarding": service}} if service else {}
    return types.SimpleNamespace(data=data)


def _json(resp):
    return resp.status, json.loads(resp.body)


def test_views_are_public_and_on_the_contract_urls():
    assert views.OnboardingCheckView.url == "/api/nexx/onboarding/check"
    assert views.OnboardingRegisterView.url == "/api/nexx/onboarding/register"
    assert views.OnboardingCheckView.requires_auth is False
    assert views.OnboardingRegisterView.requires_auth is False
    assert views.OnboardingCheckView.name != views.OnboardingRegisterView.name


async def test_check_ok():
    svc = FakeService(result={"valid": True, "expires_at": "x"})
    resp = await views.OnboardingCheckView(_hass(svc)).post(FakeRequest({"code": "c"}))
    assert _json(resp) == (200, {"valid": True, "expires_at": "x"})
    assert svc.calls == [("check", {"code": "c"})]


async def test_register_ok_is_201():
    svc = FakeService(result={"username": "ana"})
    resp = await views.OnboardingRegisterView(_hass(svc)).post(FakeRequest({"code": "c"}))
    assert _json(resp) == (201, {"username": "ana"})


async def test_onboarding_error_maps_to_status_and_code():
    svc = FakeService(error=ob.OnboardingError("code_used", "used", 410))
    resp = await views.OnboardingRegisterView(_hass(svc)).post(FakeRequest({}))
    assert _json(resp) == (410, {"error": "used", "code": "code_used"})


async def test_bad_json_is_invalid_request():
    svc = FakeService(result={})
    resp = await views.OnboardingCheckView(_hass(svc)).post(FakeRequest(raw="{nope"))
    status, body = _json(resp)
    assert (status, body["code"]) == (400, "invalid_request")
    assert svc.calls == []


async def test_not_set_up_is_503():
    resp = await views.OnboardingCheckView(_hass(None)).post(FakeRequest({"code": "c"}))
    status, body = _json(resp)
    assert (status, body["code"]) == (503, "not_ready")


async def test_unexpected_error_is_500_without_details():
    svc = FakeService(error=RuntimeError("secret detail"))
    resp = await views.OnboardingRegisterView(_hass(svc)).post(FakeRequest({}))
    status, body = _json(resp)
    assert (status, body["code"]) == (500, "internal_error")
    assert "secret" not in json.dumps(body)


class FakeRecovery:
    def __init__(self):
        self.calls = []

    async def recover(self, body):
        self.calls.append(("recover", body))
        return {"sent": True}

    async def reset(self, body):
        self.calls.append(("reset", body))
        return {"username": "ana"}


def test_recovery_views_on_the_contract_urls():
    assert views.OnboardingRecoverView.url == "/api/nexx/onboarding/recover"
    assert views.OnboardingResetView.url == "/api/nexx/onboarding/reset"
    assert views.OnboardingRecoverView.requires_auth is False
    assert views.OnboardingResetView.requires_auth is False


async def test_recover_is_202_and_reset_200_from_the_recovery_service():
    rec = FakeRecovery()
    hass = types.SimpleNamespace(data={"nexx_integration": {"recovery": rec}})
    assert _json(await views.OnboardingRecoverView(hass).post(FakeRequest({"email": "a@b.cd"}))) == (202, {"sent": True})
    assert _json(await views.OnboardingResetView(hass).post(FakeRequest({"email": "a@b.cd"}))) == (200, {"username": "ana"})
    assert [c[0] for c in rec.calls] == ["recover", "reset"]


async def test_recover_without_recovery_service_is_503():
    hass = types.SimpleNamespace(data={"nexx_integration": {"onboarding": FakeService()}})
    status, body = _json(await views.OnboardingRecoverView(hass).post(FakeRequest({"email": "a@b.cd"})))
    assert (status, body["code"]) == (503, "not_ready")
