"""Unit tests for core/automation_merge.py — pure, no Home Assistant needed.

Loads the module by path (like tests/test_identity.py) because the repo's flat
layout + HA-dependent core/__init__.py break normal `from core...` imports.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "automation_merge", REPO / "core" / "automation_merge.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check_merge_integrity = _load().check_merge_integrity


def _auto(aid, alias="x"):
    return {"id": aid, "alias": alias, "triggers": [], "actions": []}


def test_valid_merge_returns_none():
    existing = [_auto("a"), _auto("b")]
    final = existing + [_auto("c")]
    assert check_merge_integrity(final, existing) is None


def test_non_list_final():
    assert check_merge_integrity({"id": "a"}, []) is not None


def test_non_mapping_entry():
    assert check_merge_integrity([_auto("a"), "oops"], [_auto("a")]) is not None


def test_missing_id():
    bad = {"alias": "no id"}
    assert check_merge_integrity([_auto("a"), bad], [_auto("a")]) is not None


def test_duplicate_ids():
    final = [_auto("a"), _auto("a")]
    assert check_merge_integrity(final, [_auto("a")]) is not None


def test_dropped_existing_automation():
    existing = [_auto("a"), _auto("b")]
    final = [_auto("a")]  # b dropped
    assert check_merge_integrity(final, existing) is not None
