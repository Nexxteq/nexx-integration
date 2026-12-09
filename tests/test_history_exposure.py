"""History and (opt-in) state reads only reach entities exposed to Assist."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import ha_stubs
import phase0_stubs

ha_stubs.install()
phase0_stubs.install()

from core import ha_primitives  # noqa: E402
from homeassistant.components.homeassistant import exposed_entities  # noqa: E402

DENIED = "history not available for one or more requested entities"


def _state(entity_id):
    return SimpleNamespace(
        entity_id=entity_id,
        state="on",
        attributes={},
        last_changed=datetime(2026, 11, 16, tzinfo=timezone.utc),
    )


def _hass(ids):
    states = {i: _state(i) for i in ids}
    return SimpleNamespace(
        states=SimpleNamespace(
            get=lambda i: states.get(i), async_all=lambda: list(states.values())
        )
    )


def _expose(exposed, raises=False):
    def fake(hass, assistant, entity_id):
        if raises:
            raise KeyError(entity_id)
        return entity_id in exposed

    return mock.patch.object(exposed_entities, "async_should_expose", fake)


def _history(entity_ids):
    scope = mock.MagicMock()
    with mock.patch.object(ha_primitives, "recorder_session_scope", scope):
        result = asyncio.run(
            ha_primitives.query_history(_hass([]), {"entity_ids": entity_ids})
        )
    return result, scope


def test_query_history_refuses_hidden_entity():
    with _expose({"light.exposed"}):
        result, _ = _history(["light.secret_vault"])
    assert result["success"] is False
    assert result["error"] == DENIED
    assert "secret_vault" not in str(result)


def test_mixed_request_is_refused_whole():
    with _expose({"light.exposed"}):
        result, scope = _history(["light.exposed", "light.hidden"])
    assert result == {"success": False, "error": DENIED}
    scope.assert_not_called()


def test_exposure_keyerror_counts_as_hidden():
    with _expose(set(), raises=True):
        result, scope = _history(["light.exposed"])
    assert result == {"success": False, "error": DENIED}
    scope.assert_not_called()


def test_exposed_only_states_filters():
    hass = _hass(["light.a", "light.b", "light.c"])
    with _expose({"light.a", "light.c"}):
        result = asyncio.run(
            ha_primitives.get_states(hass, {"entity_ids": [], "exposed_only": True})
        )
    assert result["success"] is True
    assert set(result["data"]) == {"light.a", "light.c"}


def test_get_states_default_unchanged():
    hass = _hass(["light.a", "light.b"])
    with _expose(set()):
        result = asyncio.run(ha_primitives.get_states(hass, {"entity_ids": []}))
    assert set(result["data"]) == {"light.a", "light.b"}
