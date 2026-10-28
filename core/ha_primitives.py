"""Home Assistant primitive operations.

Each function does exactly one HA operation — no formatting, no orchestration,
no business decisions. These are the building blocks that the addon orchestrates.

All functions accept (hass, tool_args, ha_token) and return a result dict
with either {"success": True, "data": ...} or {"success": False, "error": "..."}.
"""

from __future__ import annotations

import base64
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from homeassistant.components import camera
from homeassistant.components.automation.config import _async_validate_config_item
from homeassistant.components.automation.const import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.recorder import history as recorder_history
from homeassistant.config import AUTOMATION_CONFIG_PATH
from homeassistant.const import ATTR_FRIENDLY_NAME, SERVICE_RELOAD
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.recorder import get_instance as get_recorder_instance
from homeassistant.helpers.recorder import session_scope as recorder_session_scope
import homeassistant.util.dt as dt_util

from .automation_merge import atomic_write_text, check_merge_integrity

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


def _error(message: str) -> dict[str, Any]:
    """Return an error result."""
    return {"success": False, "error": message}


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


# ---------------------------------------------------------------------------
# 1. call_service — Call any HA service
# ---------------------------------------------------------------------------

async def call_service(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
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
            domain, service, service_data, blocking=True
        )
        return _success({"domain": domain, "service": service})
    except Exception as e:
        _LOGGER.exception("Error calling service %s.%s", domain, service)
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
    """
    entity_ids: list[str] = tool_args.get("entity_ids", [])

    try:
        if entity_ids:
            states = {}
            for entity_id in entity_ids:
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

    Returns {"automations": list} on success.
    """
    import aiofiles

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    try:
        async with aiofiles.open(automations_path, encoding="utf-8") as f:
            content = await f.read()
            automations = yaml.safe_load(content)
            automations = automations if isinstance(automations, list) else []
            return _success({"automations": automations})
    except FileNotFoundError:
        return _success({"automations": []})
    except Exception as e:
        _LOGGER.exception("Error reading automations file")
        return _error(str(e))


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
        # ---- Legacy path (unchanged) ----
        import aiofiles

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
    new_id_set = set(new_ids)
    new = [a for a in automations
           if isinstance(a, dict) and a.get("id") in new_id_set]
    existing = [a for a in automations
                if not (isinstance(a, dict) and a.get("id") in new_id_set)]

    created: list[str] = []
    failed: list[dict[str, Any]] = []
    valid_new: list[dict[str, Any]] = []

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

    integrity_error = check_merge_integrity(final, existing)
    if integrity_error is not None:
        return _error(f"Refusing to write automations.yaml: {integrity_error}")

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    content = yaml.dump(final, allow_unicode=True, sort_keys=False)
    try:
        atomic_write_text(automations_path, content)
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
    import aiofiles

    automation_id = tool_args.get("automation_id", "")
    if not automation_id:
        return _error("automation_id is required")

    # Read existing automations
    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    try:
        async with aiofiles.open(automations_path, encoding="utf-8") as f:
            content = await f.read()
            automations = yaml.safe_load(content)
            automations = automations if isinstance(automations, list) else []
    except FileNotFoundError:
        return _error("automations.yaml not found")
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
        async with aiofiles.open(automations_path, "w", encoding="utf-8") as f:
            content = yaml.dump(automations, allow_unicode=True, sort_keys=False)
            await f.write(content)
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

async def query_history(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Query recorder for entity state history.

    Args (in tool_args):
        entity_ids: List of entity IDs to query
        hours_back: Number of hours of history (default 24)
    """
    entity_ids: list[str] = tool_args.get("entity_ids", [])
    hours_back: int = tool_args.get("hours_back", 24)

    if not entity_ids:
        return _error("entity_ids is required")

    now = dt_util.utcnow()
    start_time = now - timedelta(hours=hours_back)
    end_time = now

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
        return _success({})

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

    return _success(output)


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
