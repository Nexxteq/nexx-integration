"""NX-C2: the by-id automation routes and timer_cleanup need a login.

Real views from the root __init__.py (see ha_stubs.load_root_package). HA answers
401 itself when ``requires_auth`` is true and the request carries no valid token,
so the view-level checks here are the class flag and the admin gate.

GET by id stays open to any logged-in user: the app reads it with the person's
own token. DELETE by id and timer_cleanup are admin only (the API calls them with
the Supervisor token, which is admin).

The same file runs on every branch that has these views, so it spies on the
module-level helpers the views call instead of writing the file.
"""
from __future__ import annotations

import json
import types

import pytest

import ha_stubs

root = ha_stubs.load_root_package()

ADMIN = {"hass_user": types.SimpleNamespace(is_admin=True)}
NON_ADMIN = {"hass_user": types.SimpleNamespace(is_admin=False)}
ANONYMOUS_SHAPED = {}  # what a request has if the auth middleware set no user

ENTRY = "- id: a\n  alias: Normal\n"


class _FakeHass:
    def __init__(self, config_dir):
        self.config = types.SimpleNamespace(config_dir=str(config_dir))

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


@pytest.fixture
def house(tmp_path):
    path = tmp_path / "automations.yaml"
    path.write_text(ENTRY)
    return _FakeHass(tmp_path), path


@pytest.fixture
def spies(monkeypatch):
    calls = {"delete": [], "cleanup": 0}

    async def fake_delete(hass, automation_id):
        calls["delete"].append(automation_id)
        return True

    async def fake_cleanup(hass):
        calls["cleanup"] += 1
        return {"success": True, "deleted_count": 0}

    monkeypatch.setattr(root, "_delete_automation_by_id", fake_delete)
    monkeypatch.setattr(root, "_cleanup_orphaned_timer_automations", fake_cleanup)
    return calls


def test_both_views_require_auth():
    assert root.HGAAutomationView.requires_auth is True
    assert root.HGATimerCleanupView.requires_auth is True


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [NON_ADMIN, ANONYMOUS_SHAPED],
                         ids=["non-admin", "no-user"])
async def test_delete_by_id_is_forbidden_unless_admin(house, spies, request_):
    hass, path = house
    res = await root.HGAAutomationView(hass).delete(request_, "a")
    assert res.status == 403
    assert spies["delete"] == []
    assert path.read_text() == ENTRY


@pytest.mark.asyncio
async def test_admin_can_delete_by_id(house, spies):
    hass, _ = house
    res = await root.HGAAutomationView(hass).delete(ADMIN, "a")
    assert res.status == 200
    assert spies["delete"] == ["a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [NON_ADMIN, ADMIN], ids=["non-admin", "admin"])
async def test_any_logged_in_user_can_read_by_id(house, spies, request_):
    hass, path = house
    res = await root.HGAAutomationView(hass).get(request_, "a")
    assert res.status == 200
    assert json.loads(res.text)["alias"] == "Normal"
    assert path.read_text() == ENTRY


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [NON_ADMIN, ANONYMOUS_SHAPED],
                         ids=["non-admin", "no-user"])
async def test_timer_cleanup_is_forbidden_unless_admin(house, spies, request_):
    hass, path = house
    res = await root.HGATimerCleanupView(hass).post(request_)
    assert res.status == 403
    assert spies["cleanup"] == 0
    assert path.read_text() == ENTRY


@pytest.mark.asyncio
async def test_admin_can_run_timer_cleanup(house, spies):
    hass, _ = house
    res = await root.HGATimerCleanupView(hass).post(ADMIN)
    assert res.status == 200
    assert spies["cleanup"] == 1


@pytest.mark.asyncio
async def test_non_admin_cannot_replace_by_id_on_builder(house):
    """POST exists only on feat/automation-builder; it must keep its gate."""
    view = root.HGAAutomationView(house[0])
    if not hasattr(view, "post"):
        pytest.skip("no POST on this branch")
    res = await view.post(NON_ADMIN, "a")
    assert res.status == 403
    assert house[1].read_text() == ENTRY
