"""core/timer_legacy.py: old pool-timer automations (prefix fix, paused is not an orphan)."""
from __future__ import annotations

import ha_stubs

ha_stubs.install()

from core import timer_legacy as tl  # noqa: E402

NEW = {"id": "a1", "alias": "[HGA Timer:timer.hga_1] Execute: Blinds in 2 minutes",
       "description": "Timed action. Execute: turn_off."}
OLD = {"id": "a2", "alias": "[HGA Timer] Stop: Lamp",
       "description": "Timer: timer.hga_2. Revert action: turn_off."}
PAUSED = {"id": "a3", "alias": "[HGA Timer:timer.hga_3] Stop: Fan for 5 minutes"}
GONE = {"id": "a4", "alias": "[HGA Timer:timer.hga_4] Stop: Heater"}
OTHER = {"id": "a5", "alias": "Morning lights", "description": "Timer: timer.hga_1"}
NO_TIMER = {"id": "a6", "alias": "[HGA Timer] Broken"}

STATES = {"timer.hga_1": "idle", "timer.hga_2": "idle", "timer.hga_3": "paused"}


def test_timer_of_reads_alias_then_description():
    assert tl.timer_of(NEW) == "timer.hga_1"
    assert tl.timer_of(OLD) == "timer.hga_2"
    assert tl.timer_of(OTHER) is None
    assert tl.timer_of(NO_TIMER) is None


def test_orphans_current_prefix_idle_and_missing_but_not_paused():
    found = tl.orphans([NEW, OLD, PAUSED, GONE, OTHER, NO_TIMER], STATES.get)
    assert [(f["automation_id"], f["reason"]) for f in found] == [
        ("a1", "timer_idle"), ("a2", "timer_idle"), ("a4", "timer_not_found"),
    ]


def test_active_is_not_an_orphan():
    assert tl.orphans([NEW], {"timer.hga_1": "active"}.get) == []


def test_automations_for_one_helper():
    assert tl.automations_for([NEW, OLD, PAUSED, OTHER], "timer.hga_1") == ["a1"]


def test_pool_helper():
    assert tl.is_pool_helper("timer.hga_1")
    assert not tl.is_pool_helper("timer.hga_3f9a1c07")
    assert not tl.is_pool_helper(None)
