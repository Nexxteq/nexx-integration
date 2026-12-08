"""Regression tests for the add-on <-> integration startup deadlock.

Context: on a fresh HA setup the add-on cannot start until the integration
registers `/api/hga/tools`, and the integration's config flow refused to
create its entry until the add-on was reachable. That is a mutual deadlock.
The runtime (`async_setup_entry`) already treats an unreachable add-on as a
non-fatal warning; the config flow must do the same so the entry is always
created and the tools endpoint always registers.

`homeassistant` is not installed in this venv and the repo's flat package
layout breaks pytest collection, so we stub the minimal HA surface and load
`config_flow.py` by file path. Runnable directly:

    ./.venv/bin/python tests/test_config_flow_no_deadlock.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


def _install_ha_stubs() -> None:
    """Register just enough of `homeassistant` to import config_flow.py."""
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []  # mark as package

    ce = types.ModuleType("homeassistant.config_entries")

    class ConfigFlowResult(dict):
        pass

    class _FlowBase:
        def __init_subclass__(cls, **kwargs):  # swallow `domain=...`
            super().__init_subclass__()

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

        def async_show_form(self, *, step_id, data_schema=None, errors=None):
            return {"type": "form", "step_id": step_id, "errors": errors or {}}

    class ConfigFlow(_FlowBase):
        pass

    class OptionsFlow(_FlowBase):
        pass

    class ConfigEntry:
        def __init__(self, data=None, options=None):
            self.data = data or {}
            self.options = options or {}

    ce.ConfigFlow = ConfigFlow
    ce.OptionsFlow = OptionsFlow
    ce.ConfigEntry = ConfigEntry
    ce.ConfigFlowResult = ConfigFlowResult

    const = types.ModuleType("homeassistant.const")
    const.CONF_LLM_HASS_API = "llm_hass_api"

    core = types.ModuleType("homeassistant.core")
    core.callback = lambda f: f

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []

    llm = types.ModuleType("homeassistant.helpers.llm")
    llm.async_get_apis = lambda hass: []

    selector = types.ModuleType("homeassistant.helpers.selector")

    class _Passthrough:
        def __init__(self, *a, **k):
            pass

        def __call__(self, value):  # act as a voluptuous validator
            return value

    for _n in (
        "SelectSelector",
        "SelectSelectorConfig",
        "TextSelector",
        "TextSelectorConfig",
    ):
        setattr(selector, _n, _Passthrough)

    class SelectSelectorMode:
        DROPDOWN = "dropdown"

    class TextSelectorType:
        URL = "url"
        TEXT = "text"
        PASSWORD = "password"

    selector.SelectSelectorMode = SelectSelectorMode
    selector.TextSelectorType = TextSelectorType

    for name, mod in {
        "homeassistant": ha,
        "homeassistant.config_entries": ce,
        "homeassistant.const": const,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.llm": llm,
        "homeassistant.helpers.selector": selector,
    }.items():
        sys.modules.setdefault(name, mod)


def _load_config_flow():
    """Load const.py + config_flow.py as a throwaway package (relative imports)."""
    pkg = types.ModuleType("_nx")
    pkg.__path__ = [str(REPO)]
    sys.modules["_nx"] = pkg
    for modname, fname in (("_nx.const", "const.py"), ("_nx.config_flow", "config_flow.py")):
        spec = importlib.util.spec_from_file_location(modname, REPO / fname)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        spec.loader.exec_module(mod)
    return sys.modules["_nx.config_flow"]


_install_ha_stubs()
config_flow = _load_config_flow()


def test_default_addon_url_is_supervisor_dns_not_localhost():
    """`localhost` from HA Core never reaches the add-on container.

    HA add-ons address each other via the Supervisor DNS hostname (the full
    add-on slug with underscores as dashes). The Nexx Conversation add-on ships
    from the public `nexx-addons` store, whose deterministic slug prefix is
    `eba3886d`, so the default targets `eba3886d-nexx-conversation`.
    """
    url = config_flow.DEFAULT_ADDON_URL
    assert "localhost" not in url, url
    assert url == "http://eba3886d-nexx-conversation:5001", url


def test_default_nexx_api_url_is_store_hostname():
    """The Nexx API URL defaults to the public store's deterministic hostname.

    Like the add-on URL, the Nexx API add-on is addressed via the Supervisor
    DNS hostname of the public `nexx-addons` store (slug prefix `eba3886d`), so
    the default targets `eba3886d-nexx-api`. A non-store deployment can override
    it via the optional config/options field.
    """
    assert config_flow.CONF_NEXX_API_URL == "nexx_api_url"
    assert (
        config_flow.DEFAULT_NEXX_API_URL == "http://eba3886d-nexx-api:3000"
    ), config_flow.DEFAULT_NEXX_API_URL


def test_step_user_creates_entry_when_addon_unreachable():
    """The deadlock-breaker: an unreachable add-on must NOT block entry creation."""
    orig = config_flow._validate_addon_url

    async def _unreachable(url):
        return False

    config_flow._validate_addon_url = _unreachable
    try:
        flow = config_flow.HomeGenerativeAgentSlimConfigFlow()
        flow.hass = object()
        result = asyncio.run(
            flow.async_step_user({"addon_url": "http://local-nexx-conversation:5001"})
        )
    finally:
        config_flow._validate_addon_url = orig

    assert result["type"] == "create_entry", result
    assert result["data"]["addon_url"] == "http://local-nexx-conversation:5001"


def test_options_flow_creates_entry_when_addon_unreachable():
    """Same non-blocking contract for the options (reconfigure) flow."""
    orig = config_flow._validate_addon_url

    async def _unreachable(url):
        return False

    config_flow._validate_addon_url = _unreachable
    try:
        entry = sys.modules["homeassistant.config_entries"].ConfigEntry(
            data={"addon_url": "http://local-nexx-conversation:5001"}
        )
        # HA's OptionsFlow takes no constructor args since 2024.11; it provides
        # `config_entry` as a read-only property. Mirror that: construct bare and
        # let the flow read config_entry (a plain attr on the stub base).
        flow = config_flow.HomeGenerativeAgentOptionsFlow()
        flow.config_entry = entry
        flow.hass = object()
        result = asyncio.run(flow.async_step_init({"addon_url": "http://elsewhere:5001"}))
    finally:
        config_flow._validate_addon_url = orig

    assert result["type"] == "create_entry", result


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failures += 1
                print(f"FAIL {name}: {e}")
            except Exception as e:  # noqa: BLE001
                failures += 1
                print(f"ERROR {name}: {type(e).__name__}: {e}")
    print(f"\n{'OK' if failures == 0 else f'{failures} FAILURE(S)'}")
    sys.exit(1 if failures else 0)
