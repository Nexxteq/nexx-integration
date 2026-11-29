"""Test harness so tests/ can be run from a plain venv.

Run (from this folder, because pytest cannot collect from the repo root: the
root __init__.py imports Home Assistant):

    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider

Needs PyYAML and pytest. Without ``pytest-asyncio`` the ``asyncio`` marker is
run by a tiny built-in runner; without the Home Assistant pytest plugin, tests
that use the ``hass`` fixture are skipped.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
for path in (str(REPO), str(Path(__file__).resolve().parent)):
    if path not in sys.path:
        sys.path.insert(0, path)

_HAS_PYTEST_ASYNCIO = importlib.util.find_spec("pytest_asyncio") is not None
_HAS_HA_PLUGIN = (
    importlib.util.find_spec("pytest_homeassistant_custom_component") is not None
)


def pytest_configure(config):
    config.addinivalue_line("markers", "asyncio: run the coroutine test on an event loop")


if not _HAS_PYTEST_ASYNCIO:

    @pytest.hookimpl(tryfirst=True)
    def pytest_pyfunc_call(pyfuncitem):
        if inspect.iscoroutinefunction(pyfuncitem.obj):
            kwargs = {
                name: pyfuncitem.funcargs[name]
                for name in pyfuncitem._fixtureinfo.argnames
            }
            asyncio.run(pyfuncitem.obj(**kwargs))
            return True
        return None


if not _HAS_HA_PLUGIN:

    @pytest.fixture
    def hass():
        pytest.skip("needs a Home Assistant test environment (hass fixture)")
