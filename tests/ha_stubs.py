"""Minimal stand-ins for the parts of Home Assistant that core/ha_primitives.py
imports, used only when the real package is not importable (as in this repo's
.venv). ``install()`` is safe to call more than once and never replaces a
module that really imports.
"""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# module name -> attributes the code under test reads from it
_STUBS: dict[str, dict] = {
    "homeassistant": {},
    "homeassistant.components": {},
    "homeassistant.components.camera": {},
    "homeassistant.components.automation": {},
    "homeassistant.components.automation.config": {
        "_async_validate_config_item": None,  # tests patch this
    },
    "homeassistant.components.automation.const": {"DOMAIN": "automation"},
    "homeassistant.components.recorder": {},
    "homeassistant.components.recorder.history": {},
    "homeassistant.config": {"AUTOMATION_CONFIG_PATH": "automations.yaml"},
    "homeassistant.const": {
        "ATTR_FRIENDLY_NAME": "friendly_name",
        "SERVICE_RELOAD": "reload",
    },
    "homeassistant.core": {"HomeAssistant": type("HomeAssistant", (), {}),
                           "State": type("State", (), {})},
    "homeassistant.exceptions": {
        "HomeAssistantError": type("HomeAssistantError", (Exception,), {})},
    "homeassistant.helpers": {},
    "homeassistant.helpers.entity_registry": {"async_get": None},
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
