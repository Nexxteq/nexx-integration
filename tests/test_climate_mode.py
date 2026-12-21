"""resolve_hvac_mode: words the AI passes -> the entity's own hvac mode."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = (Path(__file__).resolve().parent.parent
         / "custom_components" / "nexx_integration" / "climate_mode.py")
_spec = importlib.util.spec_from_file_location("climate_mode", _PATH)
climate_mode = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(climate_mode)
resolve = climate_mode.resolve_hvac_mode

AC = ["off", "fan_only", "heat", "cool", "heat_cool", "dry"]


def test_exact_mode():
    assert resolve("heat", AC) == "heat"
    assert resolve("cool", AC) == "cool"
    assert resolve("off", AC) == "off"


def test_case_and_separators():
    assert resolve("Heat", AC) == "heat"
    assert resolve("Fan only", AC) == "fan_only"
    assert resolve("heat/cool", AC) == "heat_cool"
    assert resolve("heat-cool", AC) == "heat_cool"


def test_english_and_portuguese_words():
    assert resolve("heating", AC) == "heat"
    assert resolve("cooling", AC) == "cool"
    assert resolve("fan", AC) == "fan_only"
    assert resolve("aquecer", AC) == "heat"
    assert resolve("frio", AC) == "cool"
    assert resolve("desligar", AC) == "off"


def test_auto_falls_back_to_heat_cool():
    assert resolve("auto", AC) == "heat_cool"
    assert resolve("auto", ["off", "auto", "heat_cool"]) == "auto"


def test_mode_the_entity_lacks_is_refused():
    assert resolve("cool", ["off", "heat"]) is None
    assert resolve("dry", ["off", "heat", "cool"]) is None


def test_unknown_or_empty_input():
    assert resolve("banana", AC) is None
    assert resolve("", AC) is None
    assert resolve("heat", []) is None
    assert resolve("heat", None) is None
