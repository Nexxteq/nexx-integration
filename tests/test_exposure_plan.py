"""Load the pure planner by file path so we don't trigger the package __init__
(which imports Home Assistant, unavailable in this venv)."""
import importlib.util
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration" / "exposure_plan.py"
_spec = importlib.util.spec_from_file_location("exposure_plan", _MOD_PATH)
exposure_plan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(exposure_plan)
plan_exposure_changes = exposure_plan.plan_exposure_changes


def test_exposes_labeled_currently_unexposed():
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: False)
    assert changes == [("light.a", True)]


def test_unexposes_unlabeled_currently_exposed():
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: True)
    assert changes == [("light.b", False)]


def test_no_change_when_already_correct():
    exposed = {"light.a"}
    changes = plan_exposure_changes(["light.a", "light.b"], {"light.a"}, lambda e: e in exposed)
    assert changes == []


def test_mixed_only_returns_diffs_in_order():
    # a: labeled+off -> expose; b: unlabeled+on -> unexpose;
    # c: labeled+on -> no-op; d: unlabeled+off -> no-op
    exposed = {"light.b", "light.c"}
    changes = plan_exposure_changes(
        ["light.a", "light.b", "light.c", "light.d"],
        {"light.a", "light.c"},
        lambda e: e in exposed,
    )
    assert changes == [("light.a", True), ("light.b", False)]
