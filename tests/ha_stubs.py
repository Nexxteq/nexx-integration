"""Minimal stand-ins for the parts of Home Assistant that core/ha_primitives.py
imports, used only when the real package is not importable (as in this repo's
.venv). ``install()`` is safe to call more than once and never replaces a
module that really imports.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"

# module name -> attributes the code under test reads from it
_STUBS: dict[str, dict] = {
    "homeassistant": {},
    "homeassistant.components": {},
    "homeassistant.components.camera": {},
    "homeassistant.components.conversation": {"DOMAIN": "conversation"},
    "homeassistant.components.http": {
        "HomeAssistantView": type("HomeAssistantView", (), {})},
    "homeassistant.config_entries": {"ConfigEntry": type("ConfigEntry", (), {})},
    "homeassistant.components.automation": {},
    "homeassistant.components.automation.config": {
        "_async_validate_config_item": None,  # tests patch this
    },
    "homeassistant.components.automation.const": {"DOMAIN": "automation"},
    "homeassistant.components.recorder": {},
    "homeassistant.components.recorder.history": {"get_significant_states": None},
    "homeassistant.components.recorder.statistics": {
        "async_list_statistic_ids": None, "statistics_during_period": None},
    "homeassistant.components.homeassistant": {},
    "homeassistant.components.homeassistant.exposed_entities": {"async_should_expose": None},
    "homeassistant.config": {"AUTOMATION_CONFIG_PATH": "automations.yaml"},
    "homeassistant.const": {
        "STATE_UNAVAILABLE": "unavailable",
        "ATTR_FRIENDLY_NAME": "friendly_name",
        "SERVICE_RELOAD": "reload",
        "Platform": types.SimpleNamespace(CONVERSATION="conversation"),
    },
    "homeassistant.core": {"HomeAssistant": type("HomeAssistant", (), {}),
                           "State": type("State", (), {}),
                           "Event": type("Event", (), {}),
                           "callback": lambda fn: fn},
    "homeassistant.exceptions": {
        "HomeAssistantError": type("HomeAssistantError", (Exception,), {})},
    "homeassistant.helpers": {},
    "homeassistant.helpers.aiohttp_client": {"async_get_clientsession": None},
    "homeassistant.helpers.area_registry": {"async_get": None},
    "homeassistant.helpers.device_registry": {"async_get": None},
    "homeassistant.helpers.entity_registry": {"async_get": None},
    "homeassistant.helpers.llm": {},
    "homeassistant.helpers.recorder": {"get_instance": None,
                                       "session_scope": None},
    "homeassistant.util": {},
    "homeassistant.util.dt": {},
}


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except ImportError:
        return False


def install() -> bool:
    """Stub whatever is missing. Returns True if any stub was installed."""
    if _importable("homeassistant.components.automation.config"):
        return False  # real Home Assistant (or equivalent) is present
    for name, attrs in _STUBS.items():
        mod = sys.modules.get(name)
        if mod is None:
            mod = types.ModuleType(name)
            mod.__path__ = []  # allow submodule imports
            sys.modules[name] = mod
        for key, value in attrs.items():
            if not hasattr(mod, key):
                setattr(mod, key, value)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, mod)
    # core/__init__.py imports aiohttp and HA runtime types, none of which the
    # primitives need: register `core` as a bare package over the real folder.
    if "core" not in sys.modules:
        core = types.ModuleType("core")
        core.__path__ = [str(REPO / "core")]
        sys.modules["core"] = core
    return True


class _AioFile:
    """The part of an aiofiles file the integration reads with."""

    def __init__(self, path, encoding=None):
        self._path, self._encoding = path, encoding

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        with open(self._path, encoding=self._encoding) as handle:
            return handle.read()


def load_root_package():
    """Import the integration's root ``__init__.py``, for testing its views.

    Under a private name, so it can't collide with the bare ``core`` above. The
    parts the views don't touch (voice, native intent, exposure, floors, tool
    schemas) are empty stand-ins, because they need libraries this venv lacks.
    """
    name = "nexx_integration_under_test"
    if name in sys.modules:
        return sys.modules[name]
    install()
    if not _importable("aiofiles"):
        sys.modules["aiofiles"] = types.SimpleNamespace(open=_AioFile)
    stand_ins = {
        "core.voice_session": {"HGAVoiceSessionView": None},
        "native_intent": {"try_native_intent": None},
        "label_exposure": {"setup_label_exposure": None},
        "notify_action": {"setup_notify_action": None},
        "floor_context": {"enrich_api_prompt": None},
        "tool_schema": {"is_json_serializable": None, "schema_to_openapi": None, "tool_result_to_json": None},
    }
    for sub, attrs in stand_ins.items():
        mod = types.ModuleType(f"{name}.{sub}")
        vars(mod).update(attrs)
        sys.modules[mod.__name__] = mod
    # The real core/__init__.py is fine here too, but needs nothing the views use.
    core = types.ModuleType(f"{name}.core")
    core.__path__ = [str(REPO / "core")]
    sys.modules[core.__name__] = core
    spec = importlib.util.spec_from_file_location(
        name, REPO / "__init__.py", submodule_search_locations=[str(REPO)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
