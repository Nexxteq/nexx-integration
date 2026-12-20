"""core/onboarding_ha.py against REAL Home Assistant auth (card #55).

Pins the HA-internal auth calls onboarding relies on. Skipped when Home
Assistant is not installed (as in CI's plain venv). Run in a venv with HA:
    cd tests && <venv-with-homeassistant>/bin/python -m pytest -q -p no:cacheprovider test_onboarding_real_ha.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("homeassistant.auth.providers.homeassistant")
if "homeassistant.components.automation.config" in sys.modules and not hasattr(
    sys.modules["homeassistant.components.automation.config"], "__file__"
):
    pytest.skip("Home Assistant is stubbed in this run", allow_module_level=True)

from homeassistant.auth import auth_manager_from_config  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, REPO / "core" / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# onboarding_ha imports `.onboarding`: load both as one package.
pkg = type(sys)("nexx_ob_pkg")
pkg.__path__ = [str(REPO / "core")]
sys.modules["nexx_ob_pkg"] = pkg
ob = _load("nexx_ob_pkg.onboarding", "onboarding.py")
ob_ha = _load("nexx_ob_pkg.onboarding_ha", "onboarding_ha.py")


def _run(tmp_path, scenario, owner=True):
    async def main():
        hass = HomeAssistant(str(tmp_path))
        hass.auth = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
        if owner:  # a real box always has its owner (created by HA's own onboarding)
            await hass.auth.async_create_user("Installer")
        try:
            await scenario(hass, ob_ha.HaAuthOps(hass))
        finally:
            await hass.async_stop(force=True)

    asyncio.run(main())


def _provider(hass):
    from homeassistant.auth.providers import homeassistant as auth_ha

    return auth_ha.async_get_provider(hass)


def test_create_user_is_non_admin_and_can_log_in(tmp_path):
    async def scenario(hass, ops):
        user_id = await ops.create_user(name="Ana", username="ana", password="correct horse")
        user = await hass.auth.async_get_user(user_id)
        assert user.name == "Ana" and not user.is_admin and not user.system_generated
        assert [g.id for g in user.groups] == ["system-users"]
        assert [c.data["username"] for c in user.credentials] == ["ana"]
        await _provider(hass).async_validate_login("ana", "correct horse")
        assert user_id in await ops.existing_user_ids()

    _run(tmp_path, scenario)


def test_username_taken_creates_nothing(tmp_path):
    async def scenario(hass, ops):
        await ops.create_user(name="Ana", username="ana", password="correct horse")
        before = len(await hass.auth.async_get_users())
        with pytest.raises(ob.OnboardingError) as err:
            await ops.create_user(name="Other", username="ana", password="another pw")
        assert err.value.code == "username_taken"
        assert len(await hass.auth.async_get_users()) == before

    _run(tmp_path, scenario)


def test_remove_user_drops_user_and_login(tmp_path):
    async def scenario(hass, ops):
        user_id = await ops.create_user(name="Ana", username="ana", password="correct horse")
        await ops.remove_user(user_id, "ana")
        assert await hass.auth.async_get_user(user_id) is None
        assert _provider(hass).data.users == []
        # name is free again
        await ops.create_user(name="Ana", username="ana", password="correct horse")

    _run(tmp_path, scenario)


def test_failure_after_add_auth_rolls_back(tmp_path, monkeypatch):
    async def scenario(hass, ops):
        async def boom(*args, **kwargs):
            raise RuntimeError("link failed")

        monkeypatch.setattr(hass.auth, "async_link_user", boom)
        with pytest.raises(RuntimeError):
            await ops.create_user(name="Ana", username="ana", password="correct horse")
        assert [u for u in await hass.auth.async_get_users() if u.name == "Ana"] == []
        assert _provider(hass).data.users == []

    _run(tmp_path, scenario)


def test_box_without_owner_refuses(tmp_path):
    """HA makes the first user the owner (admin): never let a customer be that."""
    async def scenario(hass, ops):
        with pytest.raises(ob.OnboardingError) as err:
            await ops.create_user(name="Ana", username="ana", password="correct horse")
        assert (err.value.code, err.value.status) == ("not_ready", 503)
        assert await hass.auth.async_get_users() == []
        assert _provider(hass).data is None or _provider(hass).data.users == []

    _run(tmp_path, scenario, owner=False)


def _load_actions():
    """Load onboarding_actions.py + what it imports, without the package __init__ (LiveKit etc.)."""
    import types

    for name, path in (("nexx_full", REPO), ("nexx_full.core", REPO / "core")):
        mod = types.ModuleType(name)
        mod.__path__ = [str(path)]
        sys.modules[name] = mod
    for name, rel in (
        ("nexx_full.const", "const.py"),
        ("nexx_full.core.onboarding", "core/onboarding.py"),
        ("nexx_full.core.onboarding_ha", "core/onboarding_ha.py"),
        ("nexx_full.core.onboarding_views", "core/onboarding_views.py"),
        ("nexx_full.onboarding_actions", "onboarding_actions.py"),
    ):
        spec = importlib.util.spec_from_file_location(name, REPO / rel)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules["nexx_full.onboarding_actions"]


class _Entry:
    def __init__(self):
        self.unloads = []

    def async_on_unload(self, fn):
        self.unloads.append(fn)


def test_actions_end_to_end_with_real_store_and_admin_check(tmp_path):
    actions = _load_actions()
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized

    async def scenario(hass, ops):
        owner = (await hass.auth.async_get_users())[0]
        assert owner.is_admin
        views, entry = [], _Entry()
        await actions.setup_onboarding(hass, entry, views.append)
        assert [v.url for v in views] == ["/api/nexx/onboarding/check", "/api/nexx/onboarding/register"]

        out = await hass.services.async_call(
            "nexx_integration", "create_invitation", {"ha_url": "https://home.example.com", "note": "t"},
            blocking=True, return_response=True, context=Context(user_id=owner.id),
        )
        service = hass.data["nexx_integration"]["onboarding"]
        assert (await service.register({"code": out["code"], "name": "Ana", "email": "a@b.cd",
                                        "username": "ana", "password": "correct horse"})) == {"username": "ana"}
        user = next(u for u in await hass.auth.async_get_users() if u.name == "Ana")
        assert not user.is_admin

        # a non-admin (the new customer) may not create invitations
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                "nexx_integration", "create_invitation", {"ha_url": "https://home.example.com"},
                blocking=True, return_response=True, context=Context(user_id=user.id),
            )
        listed = await hass.services.async_call(
            "nexx_integration", "list_invitations", {}, blocking=True, return_response=True,
            context=Context(user_id=owner.id),
        )
        assert listed == {"invitations": []}  # the one invitation is used

        # the store survives a restart: hashes only, email kept
        await hass.async_block_till_done()
        from homeassistant.helpers.storage import Store
        await Store(hass, 1, "nexx_integration.onboarding").async_load()
        raw = (tmp_path / ".storage" / "nexx_integration.onboarding").read_text()
        assert out["code"].replace("-", "") not in raw and "a@b.cd" in raw

        for fn in entry.unloads:
            fn()
        assert not hass.services.has_service("nexx_integration", "create_invitation")
        assert "onboarding" not in hass.data["nexx_integration"]

    _run(tmp_path, scenario)
