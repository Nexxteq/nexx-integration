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


# --- tool_result_to_json: HA 2026.12 returns ToolResult from async_call_tool ---

import enum
import json
from dataclasses import dataclass
from typing import Any

tool_result_to_json = tool_schema.tool_result_to_json


class _TargetType(enum.StrEnum):
    ENTITY = "entity"


@dataclass
class _ToolResult:
    """Stand-in for HA 2026.12's llm.ToolResult(data=..., error=...)."""

    data: Any
    error: bool = False


def test_unwraps_toolresult_data():
    result = _ToolResult(
        data={
            "speech": {},
            "response_type": "action_done",
            "data": {
                "success": [{"name": "Showroom Cabinet", "type": _TargetType.ENTITY, "id": "light.x"}],
                "failed": [],
            },
        }
    )
    out = tool_result_to_json(result)
    assert out["response_type"] == "action_done"
    assert out["data"]["success"][0]["type"] == "entity"
    json.dumps(out)  # must not raise


def test_error_toolresult_keeps_data_and_flags_error():
    out = tool_result_to_json(_ToolResult(data={"error": "MatchFailedError"}, error=True))
    assert out["error"] == "MatchFailedError"
    json.dumps(out)


def test_error_toolresult_with_non_dict_data():
    out = tool_result_to_json(_ToolResult(data="boom", error=True))
    assert out == {"error": True, "result": "boom"}


def test_plain_dict_passes_through():
    """Older HA returns a plain dict: unchanged."""
    assert tool_result_to_json({"result": "ok"}) == {"result": "ok"}


def test_unknown_objects_become_strings():
    class Weird:
        def __str__(self):
            return "weird"

    out = tool_result_to_json({"x": Weird()})
    assert out == {"x": "weird"}
