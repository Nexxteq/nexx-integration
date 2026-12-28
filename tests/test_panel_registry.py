"""Nexx Panel registration rules (card #87, panel contract v1). Pure, no HA.

    ./.venv/bin/python tests/test_panel_registry.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "custom_components" / "nexx_integration"
FIX = json.loads((Path(__file__).parent / "fixtures" / "panel-contract.fixtures.json").read_text())


def _load():
    spec = importlib.util.spec_from_file_location("panel_registry", REPO / "core" / "panel_registry.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["panel_registry"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_contract_version():
    pr = _load()
    assert FIX["contract"] == "panel" and FIX["version"] == pr.PANEL_CONTRACT_VERSION
    assert set(FIX["errors"]) == set(pr.ERRORS)
    assert "announce_id" in FIX["ack"] and FIX["announce_event"]["type"] == "announce"


def test_register_new_and_again_by_same_user():
    pr = _load()
    records = {}
    r = FIX["register"]
    rec, err = pr.plan_register(records, r["panel_id"], r["name"], "user1", r["area_id"])
    assert err is None
    assert rec == {"panel_id": r["panel_id"], "name": "Kitchen", "user_id": "user1", "area_id": "kitchen"}
    records[rec["panel_id"]] = rec
    rec2, err = pr.plan_register(records, r["panel_id"], " Kitchen 2 ", "user1", None)
    assert err is None and rec2["name"] == "Kitchen 2" and rec2["area_id"] == "kitchen"  # area kept


def test_register_rules():
    pr = _load()
    records = {"a1b2c3d4e5f60718": {"panel_id": "a1b2c3d4e5f60718", "name": "K", "user_id": "u1", "area_id": None}}
    assert pr.plan_register(records, "a1b2c3d4e5f60718", "K", "u2", None)[1] == "not_owner"
    assert pr.plan_register({}, "bad id!", "K", "u1", None)[1] == "invalid_panel_id"
    assert pr.plan_register({}, "abc", "K", "u1", None)[1] == "invalid_panel_id"  # too short
    assert pr.plan_register({}, "a1b2c3d4e5f60718", "  ", "u1", None)[1] == "invalid_name"
    assert pr.plan_register({}, "a1b2c3d4e5f60718", "x" * 41, "u1", None)[1] == "invalid_name"
    many = {f"panel{i:04d}": {"panel_id": f"panel{i:04d}", "name": "P", "user_id": "u1", "area_id": None}
            for i in range(pr.MAX_PANELS_PER_USER)}
    assert pr.plan_register(many, "panelnew1", "P", "u1", None)[1] == "too_many_panels"
    assert pr.plan_register(many, "panelnew1", "P", "u2", None)[1] is None  # other user fine


def test_owner_check():
    pr = _load()
    records = {"a1b2c3d4e5f60718": {"panel_id": "a1b2c3d4e5f60718", "name": "K", "user_id": "u1", "area_id": None}}
    assert pr.owner_error(records, "a1b2c3d4e5f60718", "u1") is None
    assert pr.owner_error(records, "a1b2c3d4e5f60718", "u2") == "not_owner"
    assert pr.owner_error(records, "nope0000", "u1") == "not_registered"


def test_message_from_tts_media_id():
    pr = _load()
    mid = "media-source://tts/tts.piper?message=Dinner+is+ready&language=en&tts_options=%7B%22voice%22:%22x%22%7D"
    assert pr.message_from_media_id(mid) == "Dinner is ready"
    assert pr.message_from_media_id("media-source://tts/-stream-/abc.flac") is None
    assert pr.message_from_media_id("http://x/y.mp3") is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
