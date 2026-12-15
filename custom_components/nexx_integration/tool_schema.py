"""Schema -> OpenAPI conversion and JSON-safety guard for /api/hga/tools.

Deliberately free of Home Assistant imports so it can be unit-tested in a plain
venv (the rest of the package imports HA, which isn't available under test).

Background: HA Core >= 2026.9 converts voluptuous schemas to OpenAPI with the
`probatio` library. HA's `custom_serializer` returns probatio's UNSUPPORTED
sentinel (a `_Unsupported` instance). That object is DISTINCT from the sentinel
of the older `voluptuous_openapi` library, so converting a probatio-sourced
schema with voluptuous_openapi fails to recognise the sentinel and leaks it into
the output, which then can't be JSON-serialized ("Object of type _Unsupported is
not JSON serializable"). We therefore convert with the same library HA targets,
and additionally verify each tool is JSON-serializable so a single bad schema can
never take down the whole endpoint.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

try:
    from probatio import to_openapi as _schema_to_openapi
except (ImportError, RuntimeError):
    # Older HA still ships voluptuous_openapi (ImportError). The RuntimeError
    # guard covers the PyPI placeholder `probatio` distribution, which raises on
    # import when the real library isn't available for the running Python.
    from voluptuous_openapi import convert as _schema_to_openapi

_LOGGER = logging.getLogger(__name__)


def schema_to_openapi(
    parameters: Any, custom_serializer: Callable | None = None
) -> dict[str, Any]:
    """Convert a voluptuous parameter schema to an OpenAPI schema object."""
    return _schema_to_openapi(parameters, custom_serializer=custom_serializer)


def is_json_serializable(value: Any) -> bool:
    """Return True if `value` can be serialized to JSON.

    Used as a per-tool guard: a leaked UNSUPPORTED sentinel (or any other
    non-serializable value) makes this return False so the offending tool is
    skipped instead of failing the entire response.
    """
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def tool_result_to_json(result: Any) -> Any:
    """Turn the value of `llm_api.async_call_tool` into JSON-safe data.

    HA Core >= 2026.12 returns a `ToolResult(data=..., error=...)` object
    instead of a plain dict. Passed straight to `web.json_response` it raised
    "Object of type ToolResult is not JSON serializable" AFTER the tool had
    already run, so the device changed state but the add-on got a 500 and the
    LLM told the user there was an error. Older HA returns the dict itself.

    On an error result the data is kept (it carries HA's reason) and flagged
    with "error" so the LLM can tell the user why. Anything else that JSON
    can't encode becomes its string form (enums are str subclasses already).
    """
    if not isinstance(result, (dict, list, str, int, float, bool, type(None))) and hasattr(
        result, "data"
    ):
        data = result.data
        if getattr(result, "error", False):
            if isinstance(data, dict):
                data = {"error": True, **data}
            else:
                data = {"error": True, "result": data}
        result = data
    return json.loads(json.dumps(result, default=str))
