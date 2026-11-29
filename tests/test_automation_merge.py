"""Unit tests for core/automation_merge.py — pure, no Home Assistant needed.

Loads the module by path (like tests/test_identity.py) because the repo's flat
layout + HA-dependent core/__init__.py break normal `from core...` imports.
"""
from __future__ import annotations

import copy
import importlib.util
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"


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


NO_ID = {"alias": "Sem id", "triggers": [], "actions": []}
INT_ID = {"id": 1234, "alias": "Id numerico", "triggers": [], "actions": []}


def _copy(entry, **over):
    return {**copy.deepcopy(entry), **over}


# --- what it allows ---------------------------------------------------------


def test_valid_merge_returns_none():
    existing = [_auto("a"), _auto("b")]
    new = _auto("c")
    assert check_merge_integrity(existing + [new], existing, [new]) is None


def test_replacing_the_written_entry_is_allowed():
    existing = [_auto("a"), _auto("b")]
    new = _auto("b", "new")
    assert check_merge_integrity([_auto("a"), new], existing, [new]) is None


def test_writing_an_entry_unchanged_is_allowed():
    existing = [_auto("a")]
    assert check_merge_integrity([_auto("a")], existing, [_auto("a")]) is None


@pytest.mark.parametrize("odd", [
    NO_ID,
    INT_ID,
    {"id": None, "alias": "Id nulo"},
    {"id": "", "alias": "Id vazio"},
    {"id": [1, 2], "alias": "Id lista"},
    {"id": date(2026, 11, 4), "alias": "Id data"},
    {"alias": "Chaves mistas", True: "on", "triggers": []},
])
def test_an_existing_entry_without_a_string_id_does_not_block(odd):
    existing = [_auto("a"), odd]
    new = _auto("c")
    assert check_merge_integrity(existing + [new], existing, [new]) is None


def test_two_identical_entries_without_an_id_can_both_stay():
    existing = [NO_ID, _copy(NO_ID)]
    new = _auto("c")
    assert check_merge_integrity(existing + [new], existing, [new]) is None


def test_a_duplicate_already_in_the_file_does_not_block_a_create():
    existing = [_auto("a", "first"), _auto("a", "second")]
    new = _auto("c")
    assert check_merge_integrity(existing + [new], existing, [new]) is None


def test_a_duplicate_already_in_the_file_can_be_updated():
    existing = [_auto("a", "first"), _auto("a", "second")]
    new = _auto("a", "new")
    final = [new, _auto("a", "second")]
    assert check_merge_integrity(final, existing, [new]) is None


def test_several_new_entries_at_once_are_allowed():
    existing = [NO_ID]
    new = [_auto("c"), _auto("d")]
    assert check_merge_integrity(existing + new, existing, new) is None


# --- the shape of the result ------------------------------------------------


def test_non_list_final():
    assert "not a list" in check_merge_integrity({"id": "a"}, [], [])


def test_non_mapping_entry():
    new = _auto("a")
    assert "non-mapping" in check_merge_integrity([new, "oops"], [], [new])


def test_non_mapping_entry_already_in_the_file_still_refuses():
    new = _auto("a")
    assert "non-mapping" in check_merge_integrity(["oops", new], ["oops"], [new])


def test_a_dropped_non_mapping_entry_is_refused():
    new = _auto("a")
    assert "dropped" in check_merge_integrity([new], ["oops"], [new])


# --- the entry being written ------------------------------------------------


@pytest.mark.parametrize("bad", [
    {"alias": "no id"},
    {"id": None},
    {"id": ""},
    {"id": 1234},
    {"id": ["a"]},
])
def test_the_entry_being_written_needs_a_string_id(bad):
    assert "string id" in check_merge_integrity([_auto("a"), bad], [_auto("a")], [bad])


def test_the_entry_being_written_must_be_a_mapping():
    assert "string id" in check_merge_integrity([_auto("a")], [_auto("a")], ["not a mapping"])


def test_the_entry_being_written_must_be_in_the_result():
    existing = [_auto("a")]
    assert "not in the merged result" in check_merge_integrity(existing, existing, [_auto("c")])


def test_the_entry_in_the_result_must_be_what_was_written():
    existing = [_auto("a")]
    final = existing + [_auto("c", "something else")]
    assert "not in the merged result" in check_merge_integrity(final, existing, [_auto("c")])


def test_a_new_entry_nobody_wrote_is_refused():
    existing = [_auto("a")]
    new = _auto("c")
    assert "nobody wrote" in check_merge_integrity(existing + [new, _auto("d")], existing, [new])


def test_a_new_entry_without_an_id_nobody_wrote_is_refused():
    existing = [_auto("a")]
    new = _auto("c")
    assert "nobody wrote" in check_merge_integrity(existing + [new, NO_ID], existing, [new])


def test_merge_of_a_write_without_an_id_cannot_take_an_entry_without_an_id():
    # upsert_entry matches None == None, so this replaces "Sem id".
    bad = {"alias": "replaces it"}
    assert check_merge_integrity(upsert_entry([NO_ID], bad), [NO_ID], [bad]) is not None


# --- entries with an id must not get weaker ---------------------------------


def test_dropped_existing_automation():
    existing = [_auto("a"), _auto("b")]
    assert "dropped" in check_merge_integrity([_auto("a")], existing, [_auto("a")])


def test_changed_existing_automation_that_is_not_being_written():
    existing = [_auto("a"), _auto("b")]
    new = _auto("c")
    final = [_auto("a"), _auto("b", "changed"), new]
    assert "changed" in check_merge_integrity(final, existing, [new])


def test_new_duplicate_id():
    existing = [_auto("a")]
    new = _auto("a", "second")
    assert "duplicate" in check_merge_integrity(existing + [new], existing, [new])


def test_two_written_entries_with_one_id():
    new = [_auto("c", "1"), _auto("c", "2")]
    assert "duplicate" in check_merge_integrity(new, [], new)


def test_a_third_copy_of_a_duplicate_is_refused():
    existing = [_auto("a", "first"), _auto("a", "second")]
    new = _auto("a", "third")
    assert "duplicate" in check_merge_integrity(existing + [new], existing, [new])


def test_a_duplicate_already_in_the_file_cannot_lose_a_copy():
    existing = [_auto("a", "first"), _auto("a", "second")]
    new = _auto("a", "new")
    assert "dropped" in check_merge_integrity([new], existing, [new])


def test_a_string_id_beside_the_same_integer_id_is_a_duplicate():
    existing = [INT_ID]
    new = _auto("1234")
    assert "duplicate" in check_merge_integrity(existing + [new], existing, [new])


# --- entries without an id must be proven kept ------------------------------


@pytest.mark.parametrize("odd", [NO_ID, INT_ID])
def test_a_dropped_entry_without_a_string_id_is_refused(odd):
    new = _auto("c")
    assert "dropped" in check_merge_integrity([_auto("a"), new], [_auto("a"), odd], [new])


def test_dropping_one_of_two_identical_entries_is_refused():
    new = _auto("c")
    assert "dropped" in check_merge_integrity([NO_ID, new], [NO_ID, _copy(NO_ID)], [new])


def test_an_entry_without_an_id_cannot_be_swapped_for_the_write():
    new = _auto("c")
    assert "dropped" in check_merge_integrity([new], [NO_ID], [new])


@pytest.mark.parametrize("before,after", [
    (NO_ID, _copy(NO_ID, alias="Mudado")),
    (NO_ID, _copy(NO_ID, extra=1)),
    (NO_ID, _copy(NO_ID, triggers=[{"trigger": "time"}])),
    (INT_ID, _copy(INT_ID, alias="Mudado")),
    (INT_ID, _copy(INT_ID, id="1234")),
    (INT_ID, _copy(INT_ID, id=1235)),
    ({"id": 1, "alias": "x"}, {"id": True, "alias": "x"}),
    ({"alias": "x", "n": 1}, {"alias": "x", "n": 1.0}),
    ({"alias": "x", "n": 1}, {"alias": "x", "n": True}),
    ({"alias": "x", "d": date(2026, 11, 4)}, {"alias": "x", "d": "2026-11-04"}),
    ({"alias": "x", "n": None}, {"alias": "x"}),
])
def test_a_changed_entry_without_a_string_id_is_refused(before, after):
    new = _auto("c")
    message = check_merge_integrity([after, new], [before], [new])
    assert message is not None and "changed" in message


def test_key_order_is_not_a_change():
    new = _auto("c")
    before = {"alias": "x", "data": {"a": 1, "b": 2}}
    after = {"data": {"b": 2, "a": 1}, "alias": "x"}
    assert check_merge_integrity([after, new], [before], [new]) is None


# --- the round trip ---------------------------------------------------------


def test_a_value_that_does_not_load_back_is_refused():
    # A tuple dumps with a Python tag, which safe_load refuses.
    new = {"id": "c", "x": (1, 2)}
    assert "serialize" in check_merge_integrity([new], [], [new])


def test_a_value_that_loads_back_different_is_refused():
    odd = {"alias": "x", "n": float("nan")}
    new = _auto("c")
    assert "round-trip" in check_merge_integrity([odd, new], [odd], [new])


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
