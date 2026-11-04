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


_mod = _load()
check_merge_integrity = _mod.check_merge_integrity
atomic_write_text = _mod.atomic_write_text
config_hash = _mod.config_hash
upsert_entry = _mod.upsert_entry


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


def test_atomic_write_creates_file(tmp_path):
    target = tmp_path / "automations.yaml"
    atomic_write_text(target, "hello: world\n")
    assert target.read_text(encoding="utf-8") == "hello: world\n"


def test_atomic_write_overwrites_existing(tmp_path):
    target = tmp_path / "automations.yaml"
    target.write_text("old: data\n", encoding="utf-8")
    atomic_write_text(target, "new: data\n")
    assert target.read_text(encoding="utf-8") == "new: data\n"


def test_atomic_write_leaves_no_temp_files(tmp_path):
    target = tmp_path / "automations.yaml"
    atomic_write_text(target, "x: 1\n")
    leftovers = [p.name for p in tmp_path.iterdir() if p.name != "automations.yaml"]
    assert leftovers == []


def test_hash_ignores_key_order():
    assert config_hash({"a": 1, "b": 2}) == config_hash({"b": 2, "a": 1})


def test_hash_changes_with_content():
    assert config_hash({"a": 1}) != config_hash({"a": 2})


def test_upsert_replaces_in_place():
    out = upsert_entry([_auto("1"), _auto("2"), _auto("3")], _auto("2", "new"))
    assert [a["id"] for a in out] == ["1", "2", "3"] and out[1]["alias"] == "new"


def test_upsert_appends_new():
    assert [a["id"] for a in upsert_entry([_auto("1")], _auto("2"))] == ["1", "2"]


def test_upsert_does_not_mutate_input():
    src = [_auto("1")]
    upsert_entry(src, _auto("1", "new"))
    assert src[0]["alias"] == "x"
