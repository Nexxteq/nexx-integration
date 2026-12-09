"""Home Assistant primitive operations.

Each function does exactly one HA operation — no formatting, no orchestration,
no business decisions. These are the building blocks that the addon orchestrates.

All functions accept (hass, tool_args, ha_token) and return a result dict
with either {"success": True, "data": ...} or {"success": False, "error": "..."}.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from homeassistant.components import camera
from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.automation.config import _async_validate_config_item
from homeassistant.components.automation.const import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.recorder import history as recorder_history
from homeassistant.config import AUTOMATION_CONFIG_PATH
from homeassistant.const import ATTR_FRIENDLY_NAME, SERVICE_RELOAD
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.recorder import get_instance as get_recorder_instance
from homeassistant.helpers.recorder import session_scope as recorder_session_scope
from homeassistant.helpers import entity_registry as er
import homeassistant.util.dt as dt_util

from .automation_merge import (
    atomic_write_text,
    check_merge_integrity,
    config_hash,
    upsert_entry,
)

if TYPE_CHECKING:
    from homeassistant.core import Context

_LOGGER = logging.getLogger(__name__)

# Constants for camera image
VLM_IMAGE_WIDTH = 1280
VLM_IMAGE_HEIGHT = 720


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _success(data: Any) -> dict[str, Any]:
    """Return a success result."""
    return {"success": True, "data": data}


def _error(message: str, code: str | None = None) -> dict[str, Any]:
    """Return an error result, with an optional machine-readable ``code``."""
    result: dict[str, Any] = {"success": False, "error": message}
    if code is not None:
        result["code"] = code
    return result


def _json_safe(value: Any) -> Any:
    """Recursively coerce a value into something json.dumps can serialize.

    HA entity attributes routinely hold non-JSON types — datetimes (e.g.
    ``sun.sun``'s ``next_rising``, an automation's ``last_triggered``),
    ``timedelta``, tuples, enums. The tool-callback response is encoded with
    aiohttp's default JSON encoder, which raises ``TypeError`` on those, so a
    fetch-all ``get_states`` would 500. Normalize at the source here.
    """
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _is_exposed(hass: HomeAssistant, entity_id: str) -> bool:
    """True when the entity is exposed to the conversation assistant."""
    # Imported here so the module (and tests that predate phase 0) still load
    # where the exposed_entities component is not available.
    from homeassistant.components.homeassistant.exposed_entities import (
        async_should_expose,
    )

    try:
        return bool(async_should_expose(hass, CONVERSATION_DOMAIN, entity_id))
    except KeyError:
        return False


# ---------------------------------------------------------------------------
# 1. call_service — Call any HA service
# ---------------------------------------------------------------------------

async def call_service(
    hass: HomeAssistant,
    tool_args: dict[str, Any],
    ha_token: str = "",
    context: Context | None = None,
) -> dict[str, Any]:
    """Call any HA service.

    Args (in tool_args):
        domain: Service domain (e.g. "light")
        service: Service name (e.g. "turn_on")
        service_data: Dict of service call data (e.g. {"entity_id": "light.kitchen"})
    """
    domain = tool_args.get("domain", "")
    service = tool_args.get("service", "")
    service_data = tool_args.get("service_data", {})

    if not domain or not service:
        return _error("domain and service are required")

    try:
        await hass.services.async_call(
            domain, service, service_data, blocking=True, context=context
        )
        return _success({"domain": domain, "service": service})
    except Exception as e:
        _LOGGER.exception("Error calling service %s.%s", domain, service)
        return _error(str(e))


async def process_intent(
    hass: HomeAssistant,
    tool_args: dict[str, Any],
    ha_token: str = "",
    context: Context | None = None,
) -> dict[str, Any]:
    """Run HA's built-in conversation agent as the conversation's user.

    Same result body as POST /api/conversation/process, but the logbook and
    recorder attribute the command to ``context`` instead of the Supervisor.

    Args (in tool_args):
        text: The command text
        language: Optional language code (defaults to the HA config language)
    """
    # Imported lazily: tests that only install ha_stubs lack these names.
    from homeassistant.components import conversation
    from homeassistant.core import Context as HAContext

    text = tool_args.get("text", "")
    if not text:
        return _error("text is required")

    try:
        result = await conversation.async_converse(
            hass,
            text,
            conversation_id=None,
            context=context if context is not None else HAContext(),
            language=tool_args.get("language") or hass.config.language,
            agent_id=conversation.HOME_ASSISTANT_AGENT,
        )
        return _success(_json_safe(result.as_dict()))
    except Exception as e:
        _LOGGER.exception("Error processing intent")
        return _error(str(e))


# ---------------------------------------------------------------------------
# 2. get_states — Read entity states
# ---------------------------------------------------------------------------

async def get_states(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Read entity states.

    Args (in tool_args):
        entity_ids: List of entity IDs (optional — empty/missing = all states)
        exposed_only: When True, only entities exposed to Assist are returned
    """
    entity_ids: list[str] = tool_args.get("entity_ids", [])
    exposed_only = tool_args.get("exposed_only") is True

    try:
        if entity_ids:
            states = {}
            for entity_id in entity_ids:
                if exposed_only and not _is_exposed(hass, entity_id):
                    continue
                state = hass.states.get(entity_id)
                if state is not None:
                    states[entity_id] = {
                        "state": state.state,
                        "attributes": _json_safe(dict(state.attributes)),
                        "last_changed": state.last_changed.isoformat(),
                    }
            return _success(states)
        else:
            all_states = hass.states.async_all()
            states = {}
            for state in all_states:
                if exposed_only and not _is_exposed(hass, state.entity_id):
                    continue
                states[state.entity_id] = {
                    "state": state.state,
                    "attributes": _json_safe(dict(state.attributes)),
                    "last_changed": state.last_changed.isoformat(),
                }
            return _success(states)
    except Exception as e:
        _LOGGER.exception("Error getting states")
        return _error(str(e))


# ---------------------------------------------------------------------------
# 3. read_automations_file — Read automations.yaml
# ---------------------------------------------------------------------------

async def read_automations_file(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Read and parse the automations.yaml file.

    Returns {"automations": list, "hashes": {id: config_hash}} on success.
    ``hashes`` covers the entries with a string id (the first one if an id is
    repeated), so a caller can pass the hash of what it read as ``if_match``.
    The entries are returned as parsed, for in-process callers; the tool
    callback registers ``read_automations_file_for_tool`` instead, which makes
    them encodable.
    """
    import aiofiles

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    try:
        async with aiofiles.open(automations_path, encoding="utf-8") as f:
            content = await f.read()
            automations = yaml.safe_load(content)
            automations = automations if isinstance(automations, list) else []
            hashes: dict[str, str] = {}
            for entry in automations:
                aid = entry.get("id") if isinstance(entry, dict) else None
                if not aid or not isinstance(aid, str) or aid in hashes:
                    continue
                try:
                    hashes[aid] = config_hash(entry)
                except (TypeError, ValueError):
                    # e.g. an unquoted `on:` key beside string keys, or a
                    # self-referencing entry
                    continue
            return _success({"automations": automations, "hashes": hashes})
    except FileNotFoundError:
        return _success({"automations": [], "hashes": {}})
    except Exception as e:
        _LOGGER.exception("Error reading automations file")
        return _error(str(e))


def _wire_safe(entry: Any) -> Any:
    """Return an entry the tool callback's plain ``json.dumps`` can encode.

    Values are encoded with ``default=str`` like ``config_hash`` (an unquoted
    date reads as the text it was written as). ``default`` does not apply to
    keys, so an entry with a date key falls back to ``_json_safe``, which turns
    keys into text too. Either way one odd entry never takes the others down.
    """
    try:
        return json.loads(json.dumps(entry, default=str))
    except (TypeError, ValueError):
        return _json_safe(entry)


async def read_automations_file_for_tool(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """``read_automations_file`` for the tool callback: same result, but every
    entry is encodable (dates read as text). Hashes are of the raw entries."""
    result = await read_automations_file(hass, tool_args, ha_token)
    if result.get("success"):
        data = result["data"]
        data["automations"] = [_wire_safe(a) for a in data["automations"]]
    return result


# ---------------------------------------------------------------------------
# Shared lock for every write to automations.yaml
# ---------------------------------------------------------------------------

# Taken by every code path that writes automations.yaml, from reading the file
# until it is written (upsert and delete also hold it through the reload), so
# two writers can never lose each other's work.
# (Edits made in HA's own UI use a different lock; that race is accepted.)
_AUTOMATIONS_LOCK = asyncio.Lock()


def _read_automations_sync(path: Path) -> list[dict[str, Any]]:
    """Read automations.yaml. Missing or empty file is an empty list.

    Raises ValueError if the file holds something other than a list, and
    yaml.YAMLError if it does not parse, so a writer never overwrites a file it
    could not understand.
    """
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    data = yaml.safe_load(content)
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError("automations.yaml does not contain a list")
    return data


async def read_automations_strict(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Read the current file, raising if it can't be understood.

    For callers that must tell an empty house from an unreadable file. Needs no
    lock to read: writers replace the file atomically.
    """
    path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    return await hass.async_add_executor_job(_read_automations_sync, path)


async def _read_automations_for_write(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Read the current file from disk. Call only while holding the lock."""
    return await read_automations_strict(hass)


# ---------------------------------------------------------------------------
# 4. write_and_reload_automations — Validate, write, reload
# ---------------------------------------------------------------------------

async def write_and_reload_automations(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Validate, write automations to file, and reload.

    Two modes:
      * Legacy (no ``new_ids``): validate ``validate_ids`` (or all), write the
        whole list, reload. Unchanged behaviour for existing callers.
      * Transactional (``new_ids`` given): validate only the new automations
        (alias + HA schema), partition valid/invalid (partial success), assemble
        existing + valid-new, structural-integrity check the merge, write
        atomically, reload. Returns {created, failed}.
    """
    automations: list[dict[str, Any]] = tool_args.get("automations", [])
    new_ids: list[str] | None = tool_args.get("new_ids", None)
    validate_ids: list[str] | None = tool_args.get("validate_ids", None)

    if not isinstance(automations, list):
        return _error("automations must be a list")

    if new_ids is None:
        # ---- Legacy path (unchanged apart from the lock) ----
        import aiofiles

        async with _AUTOMATIONS_LOCK:
            for auto in automations:
                if validate_ids is not None and auto.get("id") not in validate_ids:
                    continue
                try:
                    await _async_validate_config_item(
                        hass=hass, config=auto,
                        raise_on_errors=True, warn_on_errors=False,
                    )
                except Exception as err:
                    return _error(
                        f"Validation failed for automation "
                        f"'{auto.get('alias', auto.get('id', '?'))}': {err}"
                    )

            automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
            try:
                async with aiofiles.open(automations_path, "w", encoding="utf-8") as f:
                    content = yaml.dump(automations, allow_unicode=True, sort_keys=False)
                    await f.write(content)
            except Exception as e:
                _LOGGER.exception("Error writing automations file")
                return _error(str(e))

            try:
                await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)
            except Exception as e:
                _LOGGER.exception("Error reloading automations")
                return _error(f"File written but reload failed: {e}")

            return _success({"count": len(automations)})

    # ---- Transactional path (new_ids given) ----
    # The caller's list is only a source of the *new* automations: the existing
    # ones are re-read from disk under the lock, so a write that landed after
    # the caller read the file is never lost.
    new = [a for a in automations
           if isinstance(a, dict) and a.get("id") in new_ids]

    created: list[str] = []
    failed: list[dict[str, Any]] = []
    valid_new: list[dict[str, Any]] = []

    async with _AUTOMATIONS_LOCK:
        try:
            existing = await _read_automations_for_write(hass)
        except Exception as e:
            _LOGGER.exception("Error reading automations file")
            return _error(f"Could not read automations.yaml: {e}")

        for auto in new:
            aid = auto.get("id")
            alias = (auto.get("alias") or "").strip()
            if not alias:
                failed.append({"id": aid, "reason": "missing alias"})
                continue
            try:
                await _async_validate_config_item(
                    hass=hass, config=auto,
                    raise_on_errors=True, warn_on_errors=False,
                )
            except Exception as err:
                failed.append({"id": aid, "alias": alias,
                               "reason": f"invalid automation: {err}"})
                continue
            valid_new.append(auto)
            created.append(aid)

        if not valid_new:
            return _success({"created": [], "failed": failed, "count": len(existing)})

        final = existing + valid_new

        integrity_error = check_merge_integrity(final, existing, valid_new)
        if integrity_error is not None:
            return _error(f"Refusing to write automations.yaml: {integrity_error}")

        automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
        content = yaml.dump(final, allow_unicode=True, sort_keys=False)
        try:
            await hass.async_add_executor_job(
                atomic_write_text, automations_path, content
            )
        except Exception as e:
            _LOGGER.exception("Error writing automations file")
            return _error(str(e))

        try:
            await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)
        except Exception as e:
            _LOGGER.exception("Error reloading automations")
            return _error(f"File written but reload failed: {e}")

    return _success({"created": created, "failed": failed, "count": len(final)})


# ---------------------------------------------------------------------------
# 5. delete_automation_entry — Remove automation by ID
# ---------------------------------------------------------------------------

async def delete_automation_entry(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Remove an automation from automations.yaml by ID.

    Args (in tool_args):
        automation_id: The automation ID to delete
    """
    automation_id = tool_args.get("automation_id", "")
    if not automation_id:
        return _error("automation_id is required")

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    async with _AUTOMATIONS_LOCK:
        # Read existing automations
        if not await hass.async_add_executor_job(automations_path.exists):
            return _error("automations.yaml not found")
        try:
            automations = await _read_automations_for_write(hass)
        except Exception as e:
            _LOGGER.exception("Error reading automations file")
            return _error(str(e))

        # Filter out the matching automation
        original_count = len(automations)
        automations = [a for a in automations if a.get("id") != automation_id]

        if len(automations) == original_count:
            return _error(f"Automation '{automation_id}' not found")

        # Write back
        try:
            content = yaml.dump(automations, allow_unicode=True, sort_keys=False)
            await hass.async_add_executor_job(
                atomic_write_text, automations_path, content
            )
        except Exception as e:
            _LOGGER.exception("Error writing automations file")
            return _error(str(e))

        # Reload
        try:
            await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)
        except Exception as e:
            _LOGGER.exception("Error reloading automations")
            return _error(f"Automation deleted from file but reload failed: {e}")

    _LOGGER.info("Deleted automation %s from automations.yaml", automation_id)
    return _success({"automation_id": automation_id})


# ---------------------------------------------------------------------------
# 5b. upsert_automation — create or replace one automation, safely
# ---------------------------------------------------------------------------

async def upsert_automation(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Create or replace one automation under the shared write lock.

    Args (in tool_args):
        automation: dict with an ``id`` (the automation to write)
        if_match: optional hash (``config_hash``) the current entry must have;
            otherwise the write is refused with code ``conflict``
        must_exist: optional bool; if true and the id is not in the file,
            code ``not_found``

    Returns ``{"success": True, "data": {"id", "entity_id", "hash"}}`` or
    ``{"success": False, "error", "code"}`` with code one of ``conflict``,
    ``not_found``, ``invalid``, ``write_failed`` (nothing changed) or
    ``reload_failed`` (the file was written but the reload failed).
    """
    automation = tool_args.get("automation")
    if_match = tool_args.get("if_match")
    must_exist = bool(tool_args.get("must_exist", False))

    if not isinstance(automation, dict):
        return _error("automation must be a mapping", "invalid")
    aid = automation.get("id")
    if not aid or not isinstance(aid, str):
        return _error("automation.id must be a non-empty string", "invalid")

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    async with _AUTOMATIONS_LOCK:
        # 1. Read the file as it is now.
        try:
            existing = await _read_automations_for_write(hass)
        except Exception as e:
            _LOGGER.exception("Error reading automations file")
            return _error(f"Could not read automations.yaml: {e}", "write_failed")

        current = next(
            (a for a in existing if isinstance(a, dict) and a.get("id") == aid),
            None,
        )
        if must_exist and current is None:
            return _error(f"Automation '{aid}' not found", "not_found")

        # 2. Optimistic concurrency.
        if if_match is not None and (
            current is None or config_hash(current) != if_match
        ):
            return _error(
                f"Automation '{aid}' changed since it was read", "conflict"
            )

        # 3. HA schema validation.
        try:
            await _async_validate_config_item(
                hass=hass, config=automation,
                raise_on_errors=True, warn_on_errors=False,
            )
        except Exception as err:
            return _error(f"invalid automation: {err}", "invalid")

        # 4. Merge, structural check, atomic write. The check and the dump take
        # hundreds of ms on a big file, so they leave HA's event loop too.
        final = upsert_entry(existing, automation)
        integrity_error = await hass.async_add_executor_job(
            check_merge_integrity, final, existing, [automation]
        )
        if integrity_error is not None:
            return _error(
                f"Refusing to write automations.yaml: {integrity_error}",
                "write_failed",
            )
        try:
            content = await hass.async_add_executor_job(
                partial(yaml.dump, final, allow_unicode=True, sort_keys=False)
            )
            await hass.async_add_executor_job(
                atomic_write_text, automations_path, content
            )
        except Exception as e:
            _LOGGER.exception("Error writing automations file")
            return _error(str(e), "write_failed")

        # 5. Reload and wait, so the entity exists when we answer.
        try:
            await hass.services.async_call(
                AUTOMATION_DOMAIN, SERVICE_RELOAD, blocking=True
            )
        except Exception as e:
            _LOGGER.exception("Error reloading automations")
            return _error(f"File written but reload failed: {e}", "reload_failed")

        # 6. Tell the app to refresh.
        hass.states.async_set(
            "sensor.nexx_automations_updated",
            datetime.now().isoformat(),
            {
                "reason": "updated" if current is not None else "created",
                "automation_id": aid,
            },
        )

        # 7. Resolve the entity.
        entity_id = er.async_get(hass).async_get_entity_id(
            "automation", "automation", aid
        )

    return _success({
        "id": aid,
        "entity_id": entity_id,
        "hash": config_hash(automation),
    })


# ---------------------------------------------------------------------------
# 6. set_sensor_state — Update sensor state with attributes
# ---------------------------------------------------------------------------

async def set_sensor_state(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Update a sensor's state and attributes.

    Args (in tool_args):
        entity_id: The sensor entity ID
        state: The new state value
        attributes: Dict of attributes to set
    """
    entity_id = tool_args.get("entity_id", "")
    state = tool_args.get("state", "")
    attributes = tool_args.get("attributes", {})

    if not entity_id:
        return _error("entity_id is required")

    try:
        hass.states.async_set(entity_id, state, attributes)
        return _success({"entity_id": entity_id, "state": state})
    except Exception as e:
        _LOGGER.exception("Error setting sensor state for %s", entity_id)
        return _error(str(e))


# ---------------------------------------------------------------------------
# 7. query_history — Query recorder for entity history
# ---------------------------------------------------------------------------

_END_OF_DAY_RE = re.compile(r"[T ](24):00(?::00(?:\.0+)?)?(?=$|Z|z|[+-]\d{2}:?\d{2}$)")


def _parse_history_time(value: Any, tz: tzinfo) -> datetime | None:
    """Parse an ISO 8601 string to an aware UTC datetime; naive means house-local."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    # End-of-day form "T24:00:00" (ISO 8601) is the next day at 00:00.
    next_day = False
    m = _END_OF_DAY_RE.search(text)
    if m:
        text = text[: m.start(1)] + "00" + text[m.end(1):]
        next_day = True
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if next_day:
        parsed = parsed + timedelta(days=1)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(timezone.utc)


def _history_window(
    tool_args: dict[str, Any], tz: tzinfo, now: datetime
) -> tuple[datetime, datetime]:
    """Return the (start, end) UTC window to query.

    Uses start_time/end_time when both parse and start < end (end capped at
    now). A window entirely in the future (start >= now) is empty (now, now).
    Otherwise (missing/unparseable, or inverted with start < now) falls back to the last ``hours_back`` hours.
    """
    start = _parse_history_time(tool_args.get("start_time"), tz)
    end = _parse_history_time(tool_args.get("end_time"), tz)
    if start is not None and end is not None:
        end = min(end, now)
        if start < end:
            return start, end
        if start >= now:
            # Window entirely in the future: nothing can have happened yet.
            return now, now
    hours_back = tool_args.get("hours_back", 24)
    return now - timedelta(hours=hours_back), now


async def query_history(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Query recorder for entity state history.

    Args (in tool_args):
        entity_ids: List of entity IDs to query
        hours_back: Number of hours of history (default 24)
        start_time, end_time: optional ISO 8601 window; naive values are in the
            house time zone. Used when both parse and start < end.

    The effective window is returned as a top-level ``window`` key, outside
    ``data``, whose shape stays {entity_id: [...]} for older add-ons.
    """
    entity_ids: list[str] = tool_args.get("entity_ids", [])

    if not entity_ids:
        return _error("entity_ids is required")

    if not all(_is_exposed(hass, entity_id) for entity_id in entity_ids):
        return _error("history not available for one or more requested entities")

    time_zone = hass.config.time_zone
    tz = dt_util.get_time_zone(time_zone) or timezone.utc
    start_time, end_time = _history_window(tool_args, tz, dt_util.utcnow())
    window = {
        "start": start_time.astimezone(tz).isoformat(),
        "end": end_time.astimezone(tz).isoformat(),
        "time_zone": time_zone,
    }

    try:
        with recorder_session_scope(hass=hass, read_only=True) as session:
            result = await get_recorder_instance(hass).async_add_executor_job(
                recorder_history.get_significant_states_with_session,
                hass,
                session,
                start_time,
                end_time,
                entity_ids,
                None,   # filters
                True,   # include_start_time_state
                True,   # significant_changes_only
                True,   # minimal_response
                False,  # no_attributes
                False,  # compressed_state_format
            )
    except Exception as e:
        _LOGGER.exception("Error fetching history")
        return _error(str(e))

    if not result:
        return {**_success({}), "window": window}

    # Convert to raw state change list per entity
    output: dict[str, list[dict[str, Any]]] = {}
    for entity_id, states in result.items():
        state_list = []
        for s in states:
            if isinstance(s, State):
                s = s.as_dict()
            state_list.append({
                "state": s.get("state"),
                "last_changed": s.get("last_changed"),
            })
        output[entity_id] = state_list

    return {**_success(output), "window": window}


# ---------------------------------------------------------------------------
# 8. get_camera_image — Fetch camera image as base64
# ---------------------------------------------------------------------------

async def get_camera_image(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Fetch camera image as base64.

    Args (in tool_args):
        camera_name: Friendly name of the camera (resolved to entity_id)
    """
    camera_name = tool_args.get("camera_name", "")
    if not camera_name:
        return _error("camera_name is required")

    # Resolve friendly name to entity_id
    camera_entity_id = None
    target = camera_name.strip().lower()

    for state in hass.states.async_all():
        if not state.entity_id.startswith("camera."):
            continue
        fn = state.attributes.get(ATTR_FRIENDLY_NAME, "")
        if isinstance(fn, str) and fn.strip().lower() == target:
            camera_entity_id = state.entity_id
            break

    # Fallback: construct entity_id directly
    if camera_entity_id is None:
        camera_entity_id = f"camera.{camera_name.lower().replace(' ', '_')}"

    try:
        image = await camera.async_get_image(
            hass=hass,
            entity_id=camera_entity_id,
            width=VLM_IMAGE_WIDTH,
            height=VLM_IMAGE_HEIGHT,
        )
        image_b64 = base64.b64encode(image.content).decode("utf-8")
        return _success({"image_base64": image_b64, "entity_id": camera_entity_id})
    except HomeAssistantError as e:
        _LOGGER.exception("Error getting image from camera %s", camera_entity_id)
        return _error(str(e))
