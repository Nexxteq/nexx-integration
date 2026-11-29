"""Load the pure renderer by file path so we don't trigger the package __init__
(which imports Home Assistant, unavailable in this venv)."""
import importlib.util
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration" / "floor_plan.py"
_spec = importlib.util.spec_from_file_location("floor_plan", _MOD_PATH)
floor_plan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(floor_plan)
format_floor_map = floor_plan.format_floor_map

HEADER = "Home layout — floors and the areas on each floor:"
GUARD = ("Not every area contains a controllable device; rely on the device "
         "list above for what you can actually control.")


def test_empty_returns_blank():
    assert format_floor_map([], []) == ""


def test_single_floor_no_unassigned():
    out = format_floor_map([("Ground Floor", ["Kitchen", "Living Room"])], [])
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "    - Living Room\n"
        f"{GUARD}"
    )


def test_multiple_floors_preserve_given_order():
    out = format_floor_map(
        [("Ground Floor", ["Kitchen"]), ("Basement", ["Batcave"])], []
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "- Basement:\n"
        "    - Batcave\n"
        f"{GUARD}"
    )


def test_unassigned_group_listed_last():
    out = format_floor_map(
        [("Ground Floor", ["Kitchen"])], ["Backyard", "Front Yard"]
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "- No floor assigned:\n"
        "    - Backyard\n"
        "    - Front Yard\n"
        f"{GUARD}"
    )


def test_floor_with_no_areas_skipped():
    out = format_floor_map(
        [("Empty Floor", []), ("Ground Floor", ["Kitchen"])], []
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        f"{GUARD}"
    )


def test_only_unassigned_still_renders():
    out = format_floor_map([], ["Backyard"])
    assert out == (
        f"{HEADER}\n"
        "- No floor assigned:\n"
        "    - Backyard\n"
        f"{GUARD}"
    )
