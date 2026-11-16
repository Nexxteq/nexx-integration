"""Extra Home Assistant stand-ins that event-logging phase 0 imports beyond
``ha_stubs`` (which stays a byte-for-byte copy of the shared harness).
``install()`` is idempotent and never replaces a module that really imports.
"""
from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import ha_stubs


class Context:
    """Small stand-in for homeassistant.core.Context."""

    def __init__(self, user_id=None, parent_id=None, id=None):
        self.user_id = user_id
        self.parent_id = parent_id
        self.id = id or "ctx-0"


async def _async_should_expose(hass, assistant, entity_id):  # tests patch this
    return True


def _async_should_expose_sync(hass, assistant, entity_id):
    return True


async def _async_converse(*args, **kwargs):  # tests patch this
    return None


def _utcnow():
    return datetime.now(timezone.utc)


def _get_time_zone(name):
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def _as_utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _module(name: str) -> types.ModuleType:
    mod = sys.modules.get(name)
    if mod is None:
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
        parent, _, child = name.rpartition(".")
        if parent and parent in sys.modules:
            setattr(sys.modules[parent], child, mod)
    return mod


def _set_missing(mod: types.ModuleType, **attrs) -> None:
    for key, value in attrs.items():
        if not hasattr(mod, key):
            setattr(mod, key, value)


def install() -> None:
    ha_stubs.install()
    _set_missing(_module("homeassistant.core"), Context=Context)
    _module("homeassistant.components.homeassistant")
    _set_missing(
        _module("homeassistant.components.homeassistant.exposed_entities"),
        async_should_expose=_async_should_expose_sync,
    )
    _set_missing(
        _module("homeassistant.components.conversation"),
        async_converse=_async_converse,
        HOME_ASSISTANT_AGENT="conversation.home_assistant",
    )
    _set_missing(
        _module("homeassistant.util.dt"),
        utcnow=_utcnow,
        get_time_zone=_get_time_zone,
        as_utc=_as_utc,
    )
