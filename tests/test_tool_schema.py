"""Tests for the /api/hga/tools schema conversion + JSON-safety guard.

Load the pure module by file path so we don't trigger the package __init__
(which imports Home Assistant, unavailable in this venv).
"""
import importlib.util
from pathlib import Path

import voluptuous as vol

_MOD_PATH = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration" / "tool_schema.py"
_spec = importlib.util.spec_from_file_location("tool_schema", _MOD_PATH)
tool_schema = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool_schema)

schema_to_openapi = tool_schema.schema_to_openapi
is_json_serializable = tool_schema.is_json_serializable


class _Unsupported:
    """Stand-in for probatio's UNSUPPORTED sentinel (a `_Unsupported` instance).

    Distinct from voluptuous_openapi's own sentinel, exactly as it is at runtime
    when the two libraries disagree — this is the object that leaked into the
    response and produced "Object of type _Unsupported is not JSON serializable".
    """

    def __repr__(self) -> str:
        return "UNSUPPORTED"


def test_is_json_serializable_true_for_plain_schema():
    assert is_json_serializable(
        {"type": "object", "properties": {"brightness": {"type": "integer"}}}
    )


def test_is_json_serializable_false_for_leaked_sentinel():
    # A converted tool that leaked the foreign UNSUPPORTED sentinel.
    formatted = {
        "type": "function",
        "function": {"name": "set_light", "parameters": _Unsupported()},
    }
    assert is_json_serializable(formatted) is False


def test_is_json_serializable_false_for_sentinel_nested_in_properties():
    formatted = {
        "type": "function",
        "function": {
            "name": "set_light",
            "parameters": {"type": "object", "properties": {"x": _Unsupported()}},
        },
    }
    assert is_json_serializable(formatted) is False


def test_schema_to_openapi_produces_serializable_output_for_plain_schema():
    params = schema_to_openapi(vol.Schema({vol.Required("brightness"): int}))
    assert is_json_serializable(params)
    assert params["type"] == "object"
