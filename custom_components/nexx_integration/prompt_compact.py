"""Make HA's Assist context smaller before it goes to the add-on.

Deliberately free of Home Assistant imports (unit-tested in a plain venv),
like floor_plan.py.

Every AI call carries the api_prompt and the tool list, so a token saved here
is saved on every call:

- HA writes each exposed device as three YAML lines (names / domain / areas).
  One line per device says the same: "- Cabinet light (light; Batcave)".
  Only rewritten when every entry is exactly that shape; anything else
  (an HA format change, states, attributes) leaves the block untouched.
- HA says "This device is not able to start timers." The add-on has its own
  timers (create_timed_action) and tells the AI so: the two contradicted
  each other on every turn.
- Two HA tools the add-on already covers: GetDateTime (the date and time are in
  every turn's preamble) and HassCancelAllTimers (HA's own timers, which this
  system does not use; ours are cancelled with cancel_timed_action).
"""

from __future__ import annotations

from typing import Any

import yaml

STATIC_HEADER = (
    "Static Context: An overview of the areas and the devices in this smart home:"
)
COMPACT_HEADER = (
    "Static Context: An overview of the areas and the devices in this smart home, "
    "one per line as: names (domain; areas):"
)
TIMER_DISCLAIMER = "This device is not able to start timers."

# Matched on the part after HA's "<integration>__" prefix, so a prefix change
# in HA does not bring them back.
# "broadcast" = HA's assist_satellite__broadcast: it plays on every satellite,
# unlabelled ones too; the add-on's broadcast_message (label allow-list,
# card #87) replaces it.
EXCLUDED_TOOLS = frozenset({"GetDateTime", "HassCancelAllTimers", "broadcast"})

_KEYS = {"names", "domain", "areas"}


def is_excluded_tool(name: str) -> bool:
    """True for the HA tools the add-on does not get."""
    return name.rsplit("__", 1)[-1] in EXCLUDED_TOOLS


def _entry_line(entry: dict[str, Any]) -> str:
    inside = entry["domain"]
    if entry.get("areas"):
        inside = f"{inside}; {entry['areas']}"
    return f"- {entry['names']} ({inside})"


def compact_device_list(prompt: str) -> str:
    """Rewrite HA's YAML device list to one line per device, or return it unchanged."""
    lines = prompt.split("\n")
    try:
        start = lines.index(STATIC_HEADER) + 1
    except ValueError:
        return prompt
    end = start
    while end < len(lines) and lines[end].strip():
        end += 1
    try:
        entries = yaml.safe_load("\n".join(lines[start:end]))
    except yaml.YAMLError:
        return prompt
    if not isinstance(entries, list) or not entries:
        return prompt
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not {"names", "domain"} <= entry.keys() <= _KEYS
            or not all(isinstance(v, str) and "\n" not in v for v in entry.values())
        ):
            return prompt
    compact = [COMPACT_HEADER, *(_entry_line(e) for e in entries)]
    return "\n".join(lines[: start - 1] + compact + lines[end:])


def drop_timer_disclaimer(prompt: str) -> str:
    """Remove HA's "not able to start timers" line (the add-on has timers)."""
    lines = prompt.split("\n")
    kept = [line for line in lines if line.strip() != TIMER_DISCLAIMER]
    return prompt if len(kept) == len(lines) else "\n".join(kept)


def compact_api_prompt(prompt: str) -> str:
    """Both rewrites. Never raises: any surprise returns the prompt unchanged."""
    try:
        return drop_timer_disclaimer(compact_device_list(prompt))
    except Exception:  # noqa: BLE001 - a prompt rewrite must never break a turn
        return prompt
