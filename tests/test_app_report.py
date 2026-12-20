"""POST /api/hga/bug_report: the app reports a failed call; it becomes one ERROR log record.

The Nexx Bug Reporter add-on reads that record from the HA core log (logger
custom_components.nexx_integration.app_report) and files it as component nexx_app.
Only fixed-shape fields are accepted, so nothing personal can be written to the log.

Runnable directly:

    ../nexx-integration/.venv/bin/python tests/test_app_report.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
_STUBBED = ("homeassistant", "homeassistant.components", "homeassistant.components.http")
_MISSING = object()
_saved_modules: dict = {}

mod = None  # set by setup_module


def setup_module(module=None):
    global mod
    _saved_modules.update({name: sys.modules.get(name, _MISSING) for name in _STUBBED})
    http = types.ModuleType("homeassistant.components.http")
    http.HomeAssistantView = type("HomeAssistantView", (), {})
    for name in ("homeassistant", "homeassistant.components"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["homeassistant.components.http"] = http
    spec = importlib.util.spec_from_file_location("app_report_view", REPO / "core/app_report_view.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)


def teardown_module(module=None):
    for name, old in _saved_modules.items():
        if old is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old
    _saved_modules.clear()


GOOD = {"error_type": "DioException.badResponse", "method": "POST", "route": "/api/hga/chat",
        "status": 502, "app_version": "1.9.0+42"}


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


def _post(view, body):
    logger = logging.getLogger(mod.APP_LOGGER)
    cap = _Capture()
    logger.addHandler(cap)
    try:
        resp = asyncio.run(view.post(_Request(body)))
    finally:
        logger.removeHandler(cap)
    return resp, cap.records


def test_route_and_auth():
    assert mod.HGAAppReportView.url == "/api/hga/bug_report"
    assert mod.HGAAppReportView.requires_auth is True


def test_a_good_report_is_one_error_record_of_the_app_logger():
    resp, records = _post(mod.HGAAppReportView(), dict(GOOD))
    assert resp.status == 204
    assert len(records) == 1
    r = records[0]
    assert r.levelno == logging.ERROR
    assert r.name == "custom_components.nexx_integration.app_report"
    assert r.getMessage() == "App error DioException.badResponse on POST /api/hga/chat (HTTP 502), app 1.9.0+42"


def test_method_and_status_are_optional():
    body = {"error_type": "TimeoutException", "route": "/api/websocket", "app_version": "1.9.0"}
    assert mod.format_report(body) == "App error TimeoutException on /api/websocket, app 1.9.0"


def test_anything_free_text_is_refused():
    bad = [
        {**GOOD, "error_type": "Kitchen light failed"},   # spaces: free text
        {**GOOD, "error_type": ""},
        {**GOOD, "route": "/api/nexx_api/scenes?name=Movie night"},  # query string
        {**GOOD, "route": "api/hga/chat"},               # not a path
        {**GOOD, "route": "/api/" + "x" * 200},
        {**GOOD, "status": "502"},
        {**GOOD, "status": 99},
        {**GOOD, "status": True},
        {**GOOD, "method": "post it"},
        {**GOOD, "app_version": "1.9 (Ana's phone)"},
        {**GOOD, "app_version": "AnaSilva"},              # a version starts with a digit
        {**GOOD, "message": "what the user said"},       # unknown field
        {k: v for k, v in GOOD.items() if k != "app_version"},
        ["not", "a", "dict"],
        None,
    ]
    for body in bad:
        assert mod.format_report(body) is None, body
        resp, records = _post(mod.HGAAppReportView(), body)
        assert resp.status == 400 and records == [], body


def test_unreadable_json_is_400():
    resp, records = _post(mod.HGAAppReportView(), ValueError("bad json"))
    assert resp.status == 400 and records == []


def test_rate_limit_caps_log_records():
    now = [1000.0]
    view = mod.HGAAppReportView(clock=lambda: now[0])
    statuses = [_post(view, dict(GOOD))[0].status for _ in range(mod.MAX_REPORTS + 1)]
    assert statuses[:-1] == [204] * mod.MAX_REPORTS
    assert statuses[-1] == 429
    now[0] += mod.WINDOW_S + 1
    assert _post(view, dict(GOOD))[0].status == 204


if __name__ == "__main__":
    setup_module()
    try:
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                fn()
                print("ok", name)
    finally:
        teardown_module()
