"""Nexx Integration - Slim Integration.

This is a thin integration that communicates with the HGA Add-on
for AI processing. All LLM logic runs in the add-on.
"""

from __future__ import annotations

import base64
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import yaml
from aiohttp import web

from homeassistant.components import camera
from homeassistant.components.automation.config import _async_validate_config_item
from homeassistant.components.automation.const import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.http import HomeAssistantView
from voluptuous_openapi import convert
from homeassistant.components.recorder import history as recorder_history
from homeassistant.config import AUTOMATION_CONFIG_PATH
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_FRIENDLY_NAME, SERVICE_RELOAD, Platform
from homeassistant.core import Event, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.recorder import get_instance as get_recorder_instance
from homeassistant.helpers.recorder import session_scope as recorder_session_scope
from homeassistant.util import ulid
import homeassistant.util.dt as dt_util

from .const import (
    CONF_ADDON_URL,
    CONF_INSTANCE_ID,
    CONF_INSTANCE_SECRET,
    CONF_LIVEKIT_API_KEY,
    CONF_LIVEKIT_API_SECRET,
    CONF_LIVEKIT_URL,
    DEFAULT_ADDON_URL,
    DOMAIN,
)
from .core.addon_client import AddonClient
from .core.ha_primitives import (
    call_service,
    get_states,
    read_automations_file,
    write_and_reload_automations,
    delete_automation_entry,
    set_sensor_state,
    query_history,
    get_camera_image,
)
from .core.runtime import HGAData
from .core.voice_session import HGAVoiceSessionView

if TYPE_CHECKING:
    from .core.runtime import HGAConfigEntry

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CONVERSATION]

# Constants for camera image
VLM_IMAGE_WIDTH = 1280
VLM_IMAGE_HEIGHT = 720


async def _get_camera_image(hass: HomeAssistant, camera_name: str, *, ha_token: str = "") -> dict[str, Any]:
    """Get an image from a camera and return as base64."""
    camera_entity_id = f"camera.{camera_name.lower()}"
    try:
        image = await camera.async_get_image(
            hass=hass,
            entity_id=camera_entity_id,
            width=VLM_IMAGE_WIDTH,
            height=VLM_IMAGE_HEIGHT,
        )
        image_b64 = base64.b64encode(image.content).decode("utf-8")
        return {"image_base64": image_b64}
    except HomeAssistantError as e:
        _LOGGER.exception("Error getting image from camera %s", camera_entity_id)
        return {"error": str(e)}


async def _add_automation(hass: HomeAssistant, tool_args: dict[str, Any], *, ha_token: str = "") -> str:
    """Add an automation to Home Assistant."""
    import aiofiles

    automation_yaml = tool_args.get("automation_yaml", "")
    time_pattern = tool_args.get("time_pattern", "")
    message = tool_args.get("message", "")

    # If using blueprint (time_pattern and message provided)
    if time_pattern and message:
        automation_data = {
            "alias": message,
            "description": "Created via Nexx Integration.",
            "use_blueprint": {
                "path": "home_generative_agent_blueprint.yaml",
                "input": {
                    "time_pattern": time_pattern,
                    "message": message,
                },
            },
        }
        automation_yaml = yaml.dump(automation_data)

    if not automation_yaml:
        return "Error: No automation configuration provided"

    automation_parsed = yaml.safe_load(automation_yaml)
    ha_automation_config: dict[str, Any] = {"id": ulid.ulid_now()}
    if isinstance(automation_parsed, list):
        ha_automation_config.update(automation_parsed[0])
    elif isinstance(automation_parsed, dict):
        ha_automation_config.update(automation_parsed)

    try:
        await _async_validate_config_item(
            hass=hass,
            config=ha_automation_config,
            raise_on_errors=True,
            warn_on_errors=False,
        )
    except Exception as err:
        return f"Invalid automation configuration: {err}"

    # Read existing automations
    automation_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    try:
        async with aiofiles.open(automation_path, encoding="utf-8") as f:
            existing_content = await f.read()
            existing_automations = yaml.safe_load(existing_content)
    except FileNotFoundError:
        existing_automations = None

    # Write new automation
    async with aiofiles.open(
        automation_path,
        "a" if existing_automations else "w",
        encoding="utf-8",
    ) as f:
        automation_raw = yaml.dump([ha_automation_config], allow_unicode=True, sort_keys=False)
        await f.write("\n" + automation_raw)

    # Reload automations
    await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)

    # Notify Flutter app that automations changed (via state_changed event)
    hass.states.async_set(
        "sensor.nexx_automations_updated",
        datetime.now().isoformat(),
        {"reason": "created", "automation_id": ha_automation_config['id']},
    )
    _LOGGER.info("Updated sensor.nexx_automations_updated (automation created: %s)", ha_automation_config['id'])

    return f"Added automation {ha_automation_config['id']}"


async def _get_entity_history(hass: HomeAssistant, tool_args: dict[str, Any], *, ha_token: str = "") -> dict[str, Any]:
    """Get entity state histories from Home Assistant."""
    friendly_names = tool_args.get("friendly_names", [])
    domains = tool_args.get("domains", [])
    local_start_time = tool_args.get("local_start_time", "")
    local_end_time = tool_args.get("local_end_time", "")

    if not friendly_names or not domains:
        return {"error": "friendly_names and domains are required"}

    # Find entity IDs from friendly names
    entity_ids = []
    for name, domain in zip(friendly_names, domains):
        target = name.strip().lower()
        prefix = f"{domain}."
        found = None
        for state in hass.states.async_all():
            if not state.entity_id.startswith(prefix):
                continue
            fn = state.attributes.get(ATTR_FRIENDLY_NAME, "")
            if isinstance(fn, str) and fn.strip().lower() == target:
                found = state.entity_id
                break
        if found:
            entity_ids.append(found)
        else:
            _LOGGER.warning("Entity not found: %s (%s)", name, domain)

    if not entity_ids:
        return {"error": "No matching entities found"}

    # Parse times
    now = dt_util.utcnow()
    one_day = timedelta(days=1)

    try:
        if local_start_time:
            start_time = dt_util.parse_datetime(local_start_time)
            if start_time:
                start_time = dt_util.as_utc(start_time)
            else:
                start_time = now - one_day
        else:
            start_time = now - one_day

        if local_end_time:
            end_time = dt_util.parse_datetime(local_end_time)
            if end_time:
                end_time = dt_util.as_utc(end_time)
            else:
                end_time = now
        else:
            end_time = now
    except Exception:
        _LOGGER.exception("Error parsing time")
        start_time = now - one_day
        end_time = now

    # Fetch history
    try:
        with recorder_session_scope(hass=hass, read_only=True) as session:
            result = await get_recorder_instance(hass).async_add_executor_job(
                recorder_history.get_significant_states_with_session,
                hass,
                session,
                start_time,
                end_time,
                entity_ids,
                None,  # filters
                True,  # include_start_time_state
                True,  # significant_changes_only
                True,  # minimal_response
                False,  # no_attributes
                False,  # compressed_state_format
            )
    except Exception as e:
        _LOGGER.exception("Error fetching history")
        return {"error": str(e)}

    if not result:
        return {}

    # Convert to dict format
    output = {}
    for entity_id, states in result.items():
        state_list = []
        for s in states:
            if isinstance(s, State):
                s = s.as_dict()
            state_list.append({
                "state": s.get("state"),
                "last_changed": s.get("last_changed"),
            })
        output[entity_id] = {"values": state_list}

    return output


async def _read_automations_file(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Read and parse the automations.yaml file."""
    import aiofiles

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    try:
        async with aiofiles.open(automations_path, encoding="utf-8") as f:
            content = await f.read()
            automations = yaml.safe_load(content)
            return automations if isinstance(automations, list) else []
    except FileNotFoundError:
        return []


async def _write_automations_file(
    hass: HomeAssistant, automations: list[dict[str, Any]]
) -> None:
    """Write the automations list back to automations.yaml."""
    import aiofiles

    automations_path = Path(hass.config.config_dir) / AUTOMATION_CONFIG_PATH
    async with aiofiles.open(automations_path, "w", encoding="utf-8") as f:
        content = yaml.dump(automations, allow_unicode=True, sort_keys=False)
        await f.write(content)


async def _delete_automation_by_id(hass: HomeAssistant, automation_id: str) -> bool:
    """Delete an automation from automations.yaml by ID."""
    automations = await _read_automations_file(hass)
    original_count = len(automations)

    # Filter out the automation to delete
    automations = [a for a in automations if a.get("id") != automation_id]

    if len(automations) == original_count:
        _LOGGER.warning("Automation %s not found for deletion", automation_id)
        return False

    await _write_automations_file(hass, automations)
    await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)
    _LOGGER.info("Deleted automation %s from automations.yaml", automation_id)

    # Notify Flutter app that automations changed (via state_changed event)
    hass.states.async_set(
        "sensor.nexx_automations_updated",
        datetime.now().isoformat(),
        {"reason": "deleted", "automation_id": automation_id},
    )
    _LOGGER.info("Updated sensor.nexx_automations_updated (automation deleted: %s)", automation_id)

    return True


def _create_automation_cleanup_handler(hass: HomeAssistant):
    """Create a cleanup event handler with hass captured in closure."""
    async def _handle_automation_cleanup(event: Event) -> None:
        """Handle cleanup event fired by timer automations to delete themselves."""
        automation_id = event.data.get("automation_id")
        if not automation_id:
            _LOGGER.warning("hga_automation_cleanup event missing automation_id")
            return

        await _delete_automation_by_id(hass, automation_id)

    return _handle_automation_cleanup


async def _get_automation_yaml(
    hass: HomeAssistant, automation_id: str, *, ha_token: str = ""
) -> dict[str, Any]:
    """
    Get automation YAML by ID.

    Returns a dict with:
    - yaml: The YAML string
    - alias: The automation alias
    Or:
    - error: Error message if not found
    """
    if not automation_id:
        return {"error": "automation_id is required"}

    # Read automations from file
    automations = await _read_automations_file(hass)
    if not automations:
        return {"error": "No automations found in automations.yaml"}

    # Find the automation
    for automation in automations:
        if automation.get("id") == automation_id:
            automation_yaml = yaml.dump(
                automation, allow_unicode=True, sort_keys=False
            )
            return {
                "yaml": automation_yaml,
                "alias": automation.get("alias", automation_id),
            }

    return {"error": f"Automation with ID '{automation_id}' not found"}


async def _save_automation_yaml(
    hass: HomeAssistant, automation_id: str, new_yaml: str, *, ha_token: str = ""
) -> dict[str, Any]:
    """
    Save modified automation YAML.

    Validates the YAML, replaces the automation in the file, and reloads.

    Returns a dict with:
    - success: True
    - alias: The automation alias
    Or:
    - error: Error message if validation or save fails
    """
    if not automation_id:
        return {"error": "automation_id is required"}
    if not new_yaml:
        return {"error": "new_yaml is required"}

    # Parse new YAML
    try:
        new_automation = yaml.safe_load(new_yaml)
        if not isinstance(new_automation, dict):
            return {"error": "AI returned invalid automation format. Please try again."}
    except yaml.YAMLError as err:
        _LOGGER.exception("Error parsing AI-generated YAML")
        return {"error": f"AI generated invalid YAML: {err}"}

    # Preserve the original ID (critical!)
    new_automation["id"] = automation_id

    # Validate the new automation config
    try:
        await _async_validate_config_item(
            hass=hass,
            config=new_automation,
            raise_on_errors=True,
            warn_on_errors=False,
        )
    except Exception as err:
        return {"error": f"Invalid automation configuration after modification: {err}"}

    # Read current automations
    automations = await _read_automations_file(hass)
    if not automations:
        return {"error": "No automations found in automations.yaml"}

    # Find and replace the automation
    automation_index = None
    for i, automation in enumerate(automations):
        if automation.get("id") == automation_id:
            automation_index = i
            break

    if automation_index is None:
        return {"error": f"Automation with ID '{automation_id}' not found"}

    # Replace the automation
    automations[automation_index] = new_automation

    # Write back to file
    await _write_automations_file(hass, automations)

    # Reload automations
    await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)

    # Notify Flutter app that automations changed (via state_changed event)
    hass.states.async_set(
        "sensor.nexx_automations_updated",
        datetime.now().isoformat(),
        {"reason": "updated", "automation_id": automation_id},
    )
    _LOGGER.info("Updated sensor.nexx_automations_updated (automation updated: %s)", automation_id)

    return {
        "success": True,
        "alias": new_automation.get("alias", automation_id),
    }


def _summarize_triggers(automation: dict[str, Any]) -> str:
    """Build a human-readable summary of an automation's triggers."""
    triggers = automation.get("trigger", [])
    if not isinstance(triggers, list):
        triggers = [triggers]

    summaries = []
    for t in triggers[:3]:
        if isinstance(t, dict):
            platform = t.get("platform", t.get("trigger", "unknown"))
            if platform == "time" and "at" in t:
                summaries.append(f"time ({t['at']})")
            elif platform == "state" and "entity_id" in t:
                entity = t["entity_id"]
                if isinstance(entity, list):
                    entity = entity[0] if entity else "unknown"
                summaries.append(f"state ({entity})")
            elif platform == "sun":
                event = t.get("event", "unknown")
                summaries.append(f"sun ({event})")
            else:
                summaries.append(str(platform))

    return ", ".join(summaries) if summaries else "no triggers"


async def _get_automations(
    hass: HomeAssistant, tool_args: dict[str, Any], addon_client: AddonClient, *, ha_token: str = ""
) -> str:
    """
    Search for automations matching a query using LLM-powered semantic search.

    Reads automations from HA, calls add-on for LLM matching, formats results.
    """
    query = tool_args.get("query", "")
    if not query:
        return "Error: query is required."

    # Read automations from file
    automations = await _read_automations_file(hass)
    if not automations:
        return "No automations found in automations.yaml."

    # Call add-on for LLM-powered search
    try:
        matching_ids = await addon_client.search_automations(automations, query)
    except Exception as e:
        _LOGGER.exception("Error calling add-on for automation search")
        return f"Error searching automations: {e}"

    if not matching_ids:
        # Return list of available automations for context
        available = [
            f"- {a.get('id', 'no-id')}: {a.get('alias', 'no-alias')}"
            for a in automations[:15]
        ]
        return (
            f"No automations found matching '{query}'.\n"
            f"Available automations:\n" + "\n".join(available)
        )

    # Find matching automations and return SUMMARIES (not full YAML)
    results = []
    for automation in automations:
        if automation.get("id") in matching_ids:
            auto_id = automation.get("id", "no-id")
            alias = automation.get("alias", "Unnamed")
            description = automation.get("description", "No description")
            triggers = _summarize_triggers(automation)
            results.append(
                f"ID: {auto_id}\n"
                f"   Alias: {alias}\n"
                f"   Description: {description}\n"
                f"   Triggers: {triggers}"
            )

    if not results:
        return f"No automations found with IDs: {matching_ids}"

    return (
        f"Found {len(results)} automation(s) matching '{query}':\n\n"
        + "\n\n".join(results)
        + "\n\nUse update_automation with the ID to modify any of these."
    )


# Note: _update_automation was removed - update_automation is now handled as a
# hybrid tool in the add-on (see nexx_conversation/core/graph.py _call_tools function)
# The add-on fetches YAML via _get_automation_yaml, modifies with chat model,
# and saves via _save_automation_yaml callbacks.


# ============================================================================
# Timer-Based Action Functions
# ============================================================================

# Timer pool: timer.hga_1 through timer.hga_5 (must be pre-created in HA)
HGA_TIMER_POOL = [f"timer.hga_{i}" for i in range(1, 6)]
HGA_TIMER_PREFIX = "hga_"


async def _find_available_timer(hass: HomeAssistant) -> str | None:
    """Find an idle timer from the pool.

    Returns:
        Timer entity_id if available, None if all timers are in use.
    """
    for timer_entity_id in HGA_TIMER_POOL:
        state = hass.states.get(timer_entity_id)
        if state is None:
            _LOGGER.warning("Timer %s not found - please create it in HA", timer_entity_id)
            continue
        if state.state == "idle":
            return timer_entity_id
    return None


async def _create_timed_action(
    hass: HomeAssistant, tool_args: dict[str, Any], *, ha_token: str = ""
) -> dict[str, Any]:
    """Create a timer-based automation with coordinated start/stop logic.

    Supports multiple entities grouped together with the same timer.
    Uses a pool of 5 pre-created timers (timer.hga_1 to timer.hga_5).

    The automations are designed to be one-time and will be disabled after execution.
    """
    # Parse arguments
    entity_ids = tool_args.get("entity_ids", [])
    # Backwards compatibility: support single entity_id
    if not entity_ids and tool_args.get("entity_id"):
        entity_ids = [tool_args["entity_id"]]

    action = tool_args.get("action", "turn_on")
    duration_minutes = tool_args.get("duration_minutes", 30)
    timer_mode = tool_args.get("timer_mode", "for_duration")
    revert_action = tool_args.get("revert_action", "")
    alias = tool_args.get("alias", "")

    # Validate inputs
    if not entity_ids:
        return {"error": "entity_ids is required (array of entity IDs)"}

    if not isinstance(entity_ids, list):
        entity_ids = [entity_ids]

    # Validate all entity IDs
    for eid in entity_ids:
        if not eid.count(".") == 1:
            return {"error": f"Invalid entity_id format: {eid}"}

    # Find an available timer from the pool
    timer_entity_id = await _find_available_timer(hass)
    if not timer_entity_id:
        return {
            "error": "All 5 timers are currently in use. Cancel an existing timed action first, or wait for one to complete.",
            "hint": "Use list_active_timers to see what's running.",
        }

    # Determine revert action for 'for_duration' mode
    if timer_mode == "for_duration" and not revert_action:
        if action == "turn_on":
            revert_action = "turn_off"
        elif action == "turn_off":
            revert_action = "turn_on"
        else:
            revert_action = "toggle"

    # Format duration
    hours = duration_minutes // 60
    mins = duration_minutes % 60
    duration_str = f"{hours:02d}:{mins:02d}:00"

    # Generate automation ID (only need stop automation now)
    stop_auto_id = ulid.ulid_now()

    # Build alias if not provided
    if not alias:
        # Create a summary of entities
        if len(entity_ids) == 1:
            entity_summary = entity_ids[0].split(".")[-1].replace("_", " ").title()
        else:
            entity_summary = f"{len(entity_ids)} entities"

        if timer_mode == "for_duration":
            alias = f"{entity_summary} for {duration_minutes}min"
        else:
            alias = f"{entity_summary} in {duration_minutes}min"

    # Build description with all entities for tracking
    entities_str = ", ".join(entity_ids)
    description_base = f"Created by HGA. Timer: {timer_entity_id}. Entities: {entities_str}"

    # Build action lists for multiple entities
    # Group by domain for cleaner service calls
    domain_entities: dict[str, list[str]] = {}
    for eid in entity_ids:
        domain = eid.split(".")[0]
        if domain not in domain_entities:
            domain_entities[domain] = []
        domain_entities[domain].append(eid)

    # Build start actions
    start_actions: list[dict[str, Any]] = []
    for domain, eids in domain_entities.items():
        start_actions.append({
            "service": f"{domain}.{action}",
            "target": {"entity_id": eids if len(eids) > 1 else eids[0]},
        })

    # Build revert actions (for for_duration mode)
    revert_actions: list[dict[str, Any]] = []
    if timer_mode == "for_duration":
        for domain, eids in domain_entities.items():
            revert_actions.append({
                "service": f"{domain}.{revert_action}",
                "target": {"entity_id": eids if len(eids) > 1 else eids[0]},
            })

    # Build stop automation based on mode (start actions happen directly via service calls)
    if timer_mode == "for_duration":
        # Mode: Perform action now, revert after duration
        # The stop automation reverts the action when timer finishes
        stop_automation = {
            "id": stop_auto_id,
            "alias": f"[HGA Timer:{timer_entity_id}] Stop: {alias}",
            "description": f"{description_base}. Revert action: {revert_action}.",
            "trigger": [
                {
                    "platform": "event",
                    "event_type": "timer.finished",
                    "event_data": {"entity_id": timer_entity_id},
                }
            ],
            "action": revert_actions + [
                # Cleanup: fire event to delete this automation from file
                {
                    "event": "hga_automation_cleanup",
                    "event_data": {"automation_id": stop_auto_id},
                },
            ],
            "mode": "single",
        }
    else:  # after_delay
        # Mode: Wait duration, then perform action
        # The stop automation executes the action when timer finishes
        stop_automation = {
            "id": stop_auto_id,
            "alias": f"[HGA Timer:{timer_entity_id}] Execute: {alias}",
            "description": f"{description_base}. Execute: {action}.",
            "trigger": [
                {
                    "platform": "event",
                    "event_type": "timer.finished",
                    "event_data": {"entity_id": timer_entity_id},
                }
            ],
            "action": start_actions + [
                # Cleanup: fire event to delete this automation from file
                {
                    "event": "hga_automation_cleanup",
                    "event_data": {"automation_id": stop_auto_id},
                },
            ],
            "mode": "single",
        }

    # Validate automation
    try:
        await _async_validate_config_item(
            hass=hass,
            config=stop_automation,
            raise_on_errors=True,
            warn_on_errors=False,
        )
    except Exception as err:
        _LOGGER.exception("Automation validation failed")
        return {"error": f"Invalid automation configuration: {err}"}

    # Read existing automations
    automations = await _read_automations_file(hass)

    # Add the stop automation (handles timer.finished event)
    automations.append(stop_automation)

    # Write back
    await _write_automations_file(hass, automations)

    # Reload automations
    await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)

    # Directly perform initial action and start timer (no race condition with events)
    if timer_mode == "for_duration":
        # Perform the action now (e.g., turn_on)
        for entity_id in entity_ids:
            domain = entity_id.split(".")[0]
            await hass.services.async_call(
                domain, action, {"entity_id": entity_id}
            )

    # Start the timer
    await hass.services.async_call(
        "timer", "start",
        {"entity_id": timer_entity_id, "duration": duration_str}
    )

    # Build response message
    entities_display = ", ".join(entity_ids) if len(entity_ids) <= 3 else f"{len(entity_ids)} entities"
    if timer_mode == "for_duration":
        message = f"Started: {entities_display} will {action} now and {revert_action} in {duration_minutes} minutes"
    else:
        message = f"Scheduled: {entities_display} will {action} in {duration_minutes} minutes"

    _LOGGER.info(
        "Created timed action: %s (automation_id=%s, timer=%s, entities=%s)",
        message,
        stop_auto_id,
        timer_entity_id,
        entity_ids,
    )

    # Notify Flutter app that automations changed (via state_changed event)
    hass.states.async_set(
        "sensor.nexx_automations_updated",
        datetime.now().isoformat(),
        {"reason": "timer_created", "automation_id": stop_auto_id},
    )
    _LOGGER.info("Updated sensor.nexx_automations_updated (timer automation created: %s)", stop_auto_id)

    return {
        "success": True,
        "message": message,
        "timer_entity_id": timer_entity_id,
        "entity_ids": entity_ids,
        "automation_id": stop_auto_id,
    }


async def _list_active_timers(hass: HomeAssistant, *, ha_token: str = "") -> dict[str, Any]:
    """List all HGA timers (from the pool) and their status."""
    timers = []

    for timer_entity_id in HGA_TIMER_POOL:
        state = hass.states.get(timer_entity_id)
        if state is None:
            timers.append({
                "entity_id": timer_entity_id,
                "state": "not_found",
                "note": "Timer helper not created - please create it in HA UI",
            })
        else:
            timer_info = {
                "entity_id": timer_entity_id,
                "state": state.state,
                "remaining": state.attributes.get("remaining", ""),
                "duration": state.attributes.get("duration", ""),
            }
            # If active, find the associated automation to show what entities it controls
            if state.state == "active":
                automations = await _read_automations_file(hass)
                for auto in automations:
                    if timer_entity_id in auto.get("description", ""):
                        timer_info["controlling"] = auto.get("description", "")
                        break
            timers.append(timer_info)

    # Count active vs idle
    active_count = sum(1 for t in timers if t.get("state") == "active")
    idle_count = sum(1 for t in timers if t.get("state") == "idle")

    # Also find HGA timer automations
    automations = await _read_automations_file(hass)
    timer_automations = [
        {
            "id": a.get("id"),
            "alias": a.get("alias"),
            "description": a.get("description", ""),
        }
        for a in automations
        if a.get("alias", "").startswith("[HGA Timer]")
    ]

    return {
        "timers": timers,
        "active_count": active_count,
        "idle_count": idle_count,
        "available_slots": idle_count,
        "automations": timer_automations,
        "automation_count": len(timer_automations),
    }


async def _cancel_timed_action(
    hass: HomeAssistant, tool_args: dict[str, Any], *, ha_token: str = ""
) -> dict[str, Any]:
    """Cancel an active timer and optionally clean up resources."""
    timer_entity_id = tool_args.get("timer_entity_id", "")
    cleanup = tool_args.get("cleanup", False)

    if not timer_entity_id:
        return {"error": "timer_entity_id is required (e.g., 'timer.hga_1')"}

    # Validate timer is from the pool
    if timer_entity_id not in HGA_TIMER_POOL:
        return {
            "error": f"Invalid timer: {timer_entity_id}. Must be one of: {', '.join(HGA_TIMER_POOL)}",
        }

    result: dict[str, Any] = {"success": True}
    messages = []

    # Cancel the timer
    timer_state = hass.states.get(timer_entity_id)
    if timer_state and timer_state.state == "active":
        try:
            await hass.services.async_call(
                "timer",
                "cancel",
                {"entity_id": timer_entity_id},
            )
            messages.append(f"Cancelled timer {timer_entity_id}")
        except Exception as e:
            return {"error": f"Failed to cancel timer: {e}"}
    else:
        state_str = timer_state.state if timer_state else "not found"
        messages.append(f"Timer {timer_entity_id} was not active (state: {state_str})")

    if cleanup:
        # Find and remove associated automations
        automations = await _read_automations_file(hass)

        # Filter out automations that reference this timer in their description
        original_count = len(automations)
        filtered = [
            a for a in automations
            if timer_entity_id not in a.get("description", "")
        ]

        removed_count = original_count - len(filtered)
        if removed_count > 0:
            await _write_automations_file(hass, filtered)
            await hass.services.async_call(AUTOMATION_DOMAIN, SERVICE_RELOAD)
            messages.append(f"Removed {removed_count} associated automation(s)")
            result["automations_removed"] = removed_count

            # Notify Flutter app that automations changed (via state_changed event)
            hass.states.async_set(
                "sensor.nexx_automations_updated",
                datetime.now().isoformat(),
                {"reason": "timer_removed", "count": removed_count},
            )
            _LOGGER.info("Updated sensor.nexx_automations_updated (timer automations removed: %d)", removed_count)

    result["message"] = ". ".join(messages)
    return result


async def _cleanup_orphaned_timer_automations(hass: HomeAssistant) -> dict[str, Any]:
    """
    Find and delete [HGA Timer] automations whose timers are not running.

    This cleans up orphaned automations when timers are cancelled externally
    (e.g., via HA UI) without going through the cancel_timed_action tool.
    """
    automations = await _read_automations_file(hass)

    # Find HGA Timer automations
    hga_timer_automations = [
        a for a in automations
        if a.get("alias", "").startswith("[HGA Timer]")
    ]

    if not hga_timer_automations:
        return {
            "success": True,
            "message": "No HGA Timer automations found",
            "deleted_count": 0,
            "deleted_automations": [],
        }

    # Check each automation's timer status
    orphaned = []
    for auto in hga_timer_automations:
        description = auto.get("description", "")
        automation_id = auto.get("id")
        alias = auto.get("alias", "")

        # Extract timer entity ID from description (format: "Timer: timer.hga_X")
        timer_entity_id = None
        if "Timer: " in description:
            # Parse "Timer: timer.hga_1" from description
            start = description.find("Timer: ") + len("Timer: ")
            remaining = description[start:]
            # Find the end of the timer entity ID (next period+space or end of string)
            if ". " in remaining:
                timer_entity_id = remaining[:remaining.find(". ")]
            else:
                timer_entity_id = remaining.split()[0] if remaining else None

        if not timer_entity_id:
            # Can't determine timer, skip
            _LOGGER.warning("Could not extract timer ID from automation %s", automation_id)
            continue

        # Check timer state
        timer_state = hass.states.get(timer_entity_id)
        if timer_state is None:
            # Timer doesn't exist - orphaned
            orphaned.append({
                "automation_id": automation_id,
                "alias": alias,
                "timer_entity_id": timer_entity_id,
                "reason": "timer_not_found",
            })
        elif timer_state.state in ("idle", "paused"):
            # Timer is not active - orphaned
            orphaned.append({
                "automation_id": automation_id,
                "alias": alias,
                "timer_entity_id": timer_entity_id,
                "reason": f"timer_{timer_state.state}",
            })

    if not orphaned:
        return {
            "success": True,
            "message": "No orphaned timer automations found",
            "checked_count": len(hga_timer_automations),
            "deleted_count": 0,
            "deleted_automations": [],
        }

    # Delete orphaned automations
    deleted = []
    for item in orphaned:
        success = await _delete_automation_by_id(hass, item["automation_id"])
        if success:
            deleted.append(item)
            _LOGGER.info(
                "Cleaned up orphaned timer automation: %s (timer %s was %s)",
                item["alias"],
                item["timer_entity_id"],
                item["reason"],
            )

    return {
        "success": True,
        "message": f"Deleted {len(deleted)} orphaned timer automation(s)",
        "checked_count": len(hga_timer_automations),
        "deleted_count": len(deleted),
        "deleted_automations": deleted,
    }


def _format_tool_for_openai(
    tool: llm.Tool, custom_serializer: Any | None = None
) -> dict[str, Any]:
    """Format Home Assistant LLM tools to be compatible with OpenAI format."""
    tool_spec = {
        "name": tool.name,
        "parameters": convert(tool.parameters, custom_serializer=custom_serializer),
    }
    if tool.description:
        tool_spec["description"] = tool.description
    return {"type": "function", "function": tool_spec}


class HGAToolsView(HomeAssistantView):
    """Endpoint for add-on to fetch available HA tools on-demand.

    This endpoint provides tool schemas and api_prompt for the add-on.
    Security credentials (instance_id, instance_secret) are ONLY returned
    if the request includes valid authentication (Bearer token).

    This prevents exposure of security credentials to unauthenticated clients
    while still allowing the add-on (which uses SUPERVISOR_TOKEN) to fetch them.
    """

    url = "/api/hga/tools"
    name = "api:hga:tools"
    requires_auth = False  # Tools can be fetched without auth, but secrets require it

    def __init__(self, hass: HomeAssistant, instance_id: str, instance_secret: str) -> None:
        """Initialize the view."""
        self._hass = hass
        self._instance_id = instance_id
        self._instance_secret = instance_secret

    async def get(self, request: web.Request) -> web.Response:
        """Return available HA tools and api_prompt.

        Response (unauthenticated):
        {
            "tools": [...],
            "api_prompt": "..."
        }

        Response (authenticated - with Bearer token):
        {
            "tools": [...],
            "api_prompt": "...",
            "instance_id": "...",
            "instance_secret": "..."
        }
        """
        try:
            # Create LLM context (no conversation-specific context needed)
            llm_context = llm.LLMContext(
                platform=DOMAIN,
                context=None,
                language=self._hass.config.language,
                assistant=CONVERSATION_DOMAIN,
                device_id=None,
            )

            # Get LLM API
            llm_api = await llm.async_get_api(self._hass, "assist", llm_context)

            # Format tools for OpenAI
            ha_tools: list[dict[str, Any]] = []
            if llm_api and llm_api.tools:
                ha_tools = [
                    _format_tool_for_openai(tool, llm_api.custom_serializer)
                    for tool in llm_api.tools
                ]

            # Build response - always include tools
            response: dict[str, Any] = {
                "tools": ha_tools,
                "api_prompt": llm_api.api_prompt if llm_api else "",
            }

            # Only include security credentials if authenticated
            # This prevents exposure via unauthenticated requests
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                response["instance_id"] = self._instance_id
                response["instance_secret"] = self._instance_secret
                _LOGGER.debug(
                    "Tools endpoint (authenticated): returning %d tools with security credentials",
                    len(ha_tools),
                )
            else:
                _LOGGER.debug(
                    "Tools endpoint (unauthenticated): returning %d tools WITHOUT security credentials",
                    len(ha_tools),
                )

            return web.json_response(response)

        except Exception as e:
            _LOGGER.exception("Failed to get tools")
            return web.json_response({"error": str(e)}, status=500)


class HGAToolCallbackView(HomeAssistantView):
    """Handle tool callback requests from the HGA Add-on."""

    url = "/api/hga/tool_callback/{conversation_id}"
    name = "api:hga:tool_callback"
    requires_auth = False  # Add-on handles its own auth

    def __init__(self, hass: HomeAssistant, runtime_data: HGAData) -> None:
        """Initialize the view."""
        self._hass = hass
        self._runtime_data = runtime_data

    async def post(self, request: web.Request, conversation_id: str) -> web.Response:
        """Handle tool execution callback from add-on."""
        try:
            data = await request.json()
            tool_name = data.get("tool_name")
            tool_args = data.get("tool_args", {})
            ha_token = data.get("ha_token", "")

            _LOGGER.info(
                "=== TOOL CALLBACK ===\n"
                "  conversation_id: %s\n"
                "  tool_name: %s\n"
                "  tool_args: %s",
                conversation_id,
                tool_name,
                tool_args,
            )

            # New primitive dispatch — runs BEFORE the legacy if/elif chain.
            # Primitive names all start with "_" and use underscored identifiers.
            # "_get_camera_image_v2" avoids collision with the legacy "_get_camera_image"
            # handler below; the addon will switch to _v2 in Phase 3, then we rename.
            PRIMITIVES = {
                "_call_service": call_service,
                "_get_states": get_states,
                "_read_automations_file": read_automations_file,
                "_write_and_reload_automations": write_and_reload_automations,
                "_delete_automation_entry": delete_automation_entry,
                "_set_sensor_state": set_sensor_state,
                "_query_history": query_history,
                "_get_camera_image_v2": get_camera_image,  # v2 to avoid conflict with existing _get_camera_image
            }

            handler = PRIMITIVES.get(tool_name)
            if handler:
                try:
                    result = await handler(self._hass, tool_args, ha_token)
                    return web.json_response(result)
                except Exception as err:
                    _LOGGER.error("Primitive %s failed: %s", tool_name, err)
                    return web.json_response(
                        {"success": False, "error": f"Primitive failed: {err}"},
                        status=500,
                    )

            # --- Existing dispatch chain below (kept for backward compatibility) ---

            # Handle special internal tools that don't go through LLM API
            if tool_name == "_get_camera_image":
                camera_name = tool_args.get("camera_name", "")
                result = await _get_camera_image(self._hass, camera_name, ha_token=ha_token)
                _LOGGER.info("  result (_get_camera_image): %s", result)
                return web.json_response({"result": result})

            if tool_name == "_get_automation_yaml":
                automation_id = tool_args.get("automation_id", "")
                result = await _get_automation_yaml(self._hass, automation_id, ha_token=ha_token)
                _LOGGER.info(
                    "  result (_get_automation_yaml): %s",
                    result if "error" in result else f"yaml length: {len(result.get('yaml', ''))}"
                )
                return web.json_response({"result": result})

            if tool_name == "_save_automation_yaml":
                automation_id = tool_args.get("automation_id", "")
                new_yaml = tool_args.get("new_yaml", "")
                result = await _save_automation_yaml(self._hass, automation_id, new_yaml, ha_token=ha_token)
                _LOGGER.info("  result (_save_automation_yaml): %s", result)
                return web.json_response({"result": result})

            if tool_name == "add_automation":
                result = await _add_automation(self._hass, tool_args, ha_token=ha_token)
                _LOGGER.info("  result (add_automation): %s", result)
                return web.json_response({"result": result})

            if tool_name == "get_entity_history":
                result = await _get_entity_history(self._hass, tool_args, ha_token=ha_token)
                _LOGGER.info("  result (get_entity_history): %s", result)
                return web.json_response({"result": result})

            if tool_name == "get_automations":
                result = await _get_automations(
                    self._hass, tool_args, self._runtime_data.addon_client, ha_token=ha_token
                )
                _LOGGER.info("  result (get_automations): %s", result[:200] if result else result)
                return web.json_response({"result": result})

            # Timer-based action tools
            if tool_name == "create_timed_action":
                result = await _create_timed_action(self._hass, tool_args, ha_token=ha_token)
                _LOGGER.info("  result (create_timed_action): %s", result)
                return web.json_response({"result": result})

            if tool_name == "list_active_timers":
                result = await _list_active_timers(self._hass, ha_token=ha_token)
                _LOGGER.info("  result (list_active_timers): %s", result)
                return web.json_response({"result": result})

            if tool_name == "cancel_timed_action":
                result = await _cancel_timed_action(self._hass, tool_args, ha_token=ha_token)
                _LOGGER.info("  result (cancel_timed_action): %s", result)
                return web.json_response({"result": result})

            # Scene change notification (called by addon after direct Nexx API calls)
            if tool_name == "_notify_scene_change":
                reason = tool_args.get("reason", "updated")
                scene_id = tool_args.get("scene_id", "")
                name = tool_args.get("name", "")
                self._hass.states.async_set(
                    "sensor.nexx_scenes_updated",
                    datetime.now().isoformat(),
                    {"reason": reason, "scene_id": scene_id, "name": name},
                )
                _LOGGER.info("Updated sensor.nexx_scenes_updated (scene %s: %s)", reason, scene_id)
                return web.json_response({"result": {"success": True}})

            # Note: update_automation is now handled as a hybrid tool in the add-on
            # (see nexx_conversation/core/graph.py _call_tools function)

            # Get the LLM API for this conversation (for HA-native tools)
            # If no llm_api exists (e.g., direct LiveKit connection via agents-playground),
            # create one on-demand
            llm_api = self._runtime_data.get_llm_api(conversation_id)
            if llm_api is None:
                _LOGGER.info(
                    "Creating on-demand LLM API for conversation %s", conversation_id
                )
                try:
                    llm_context = llm.LLMContext(
                        platform=DOMAIN,
                        context=None,
                        language=self._hass.config.language,
                        assistant=CONVERSATION_DOMAIN,
                        device_id=None,
                    )
                    llm_api = await llm.async_get_api(self._hass, "assist", llm_context)
                    # Register it for future calls in this conversation
                    self._runtime_data.register_llm_api(conversation_id, llm_api)
                except Exception as e:
                    _LOGGER.exception("Failed to create LLM API for conversation %s", conversation_id)
                    return web.json_response(
                        {"error": f"Failed to create LLM context: {e}"},
                        status=500,
                    )

            # Execute the tool using the LLM API's async_call_tool method
            # This matches how the original HGA implementation calls HA tools
            tool_input = llm.ToolInput(tool_name=tool_name, tool_args=tool_args)
            _LOGGER.info("  Calling llm_api.async_call_tool with: %s", tool_input)
            try:
                result = await llm_api.async_call_tool(tool_input)
                _LOGGER.info(
                    "=== TOOL RESULT ===\n"
                    "  tool_name: %s\n"
                    "  result: %s",
                    tool_name,
                    result,
                )
                return web.json_response({"result": result})
            except Exception as e:
                _LOGGER.exception(
                    "=== TOOL EXECUTION FAILED ===\n"
                    "  tool_name: %s\n"
                    "  error: %s",
                    tool_name,
                    e,
                )
                return web.json_response(
                    {"error": f"Tool execution failed: {e}"},
                    status=500,
                )

        except Exception as e:
            _LOGGER.exception("Tool callback request failed: %s", e)
            return web.json_response({"error": str(e)}, status=500)


class HGAChatView(HomeAssistantView):
    """Direct chat endpoint that bypasses HA's conversation API.

    This endpoint provides the same flow as the voice session but for text:
    1. Register llm_api for tool callbacks
    2. Forward minimal request to add-on
    3. Return response

    The add-on fetches tools from /api/hga/tools and derives callback URL.
    """

    url = "/api/hga/chat"
    name = "api:hga:chat"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, runtime_data: HGAData) -> None:
        """Initialize the view."""
        self._hass = hass
        self._runtime_data = runtime_data

    async def post(self, request: web.Request) -> web.Response:
        """Process a chat request.

        Request body:
        {
            "text": "Turn on the lights",
            "conversation_id": "optional-uuid",
            "user_id": "optional-user-id",
            "context_metadata": {}
        }

        Response:
        {
            "response": "Done! I turned on the lights.",
            "conversation_id": "generated-or-provided-id"
        }
        """
        try:
            # Parse request
            try:
                data = await request.json()
            except Exception:
                return web.json_response(
                    {"error": "Invalid JSON body"},
                    status=400,
                )

            text = data.get("text", "").strip()
            if not text:
                return web.json_response(
                    {"error": "text is required"},
                    status=400,
                )

            conversation_id = data.get("conversation_id") or str(uuid4())
            context_metadata = data.get("context_metadata", {})
            device_id = data.get("device_id")
            language = data.get("language") or self._hass.config.language

            # Get user from request
            user = request.get("hass_user")
            user_id = data.get("user_id") or (user.id if user else "default_user")

            # Extract HA token from Authorization header for downstream API calls
            ha_token = ""
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                ha_token = auth_header[7:]  # Remove "Bearer " prefix

            _LOGGER.info(
                "Chat request: text=%s..., conversation_id=%s, has_token=%s, context_metadata=%s",
                text[:50] if len(text) > 50 else text,
                conversation_id,
                bool(ha_token),
                context_metadata,
            )

            # Register LLM API for tool callbacks
            # The add-on will call /api/hga/tool_callback/{conversation_id}
            llm_api = None
            try:
                llm_context = llm.LLMContext(
                    platform=DOMAIN,
                    context=request.get("hass_context"),
                    language=language,
                    assistant=CONVERSATION_DOMAIN,
                    device_id=device_id,
                )
                llm_api = await llm.async_get_api(self._hass, "assist", llm_context)
                self._runtime_data.register_llm_api(conversation_id, llm_api)
                _LOGGER.debug("Registered LLM API for chat session %s", conversation_id)
            except Exception as e:
                _LOGGER.warning("Failed to register LLM API: %s", e)

            try:
                # Get tools from LLM API to push with the request
                if llm_api and llm_api.tools:
                    pushed_tools = [
                        _format_tool_for_openai(tool, llm_api.custom_serializer)
                        for tool in llm_api.tools
                    ]
                    pushed_api_prompt = llm_api.api_prompt
                else:
                    pushed_tools = None
                    pushed_api_prompt = ""

                # Forward to add-on with pushed tools
                response_text = await self._runtime_data.addon_client.conversation(
                    text=text,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    context_metadata=context_metadata,
                    ha_token=ha_token,
                    ha_tools=pushed_tools,
                    ha_api_prompt=pushed_api_prompt,
                )

                _LOGGER.info(
                    "Chat response: %d chars for conversation %s",
                    len(response_text) if response_text else 0,
                    conversation_id,
                )

                return web.json_response({
                    "response": response_text,
                    "conversation_id": conversation_id,
                })

            finally:
                # Unregister LLM API after conversation completes
                self._runtime_data.unregister_llm_api(conversation_id)
                _LOGGER.debug("Unregistered LLM API for chat session %s", conversation_id)

        except Exception as e:
            _LOGGER.exception("Chat request failed")
            return web.json_response({"error": str(e)}, status=500)


class HGADeleteAutomationView(HomeAssistantView):
    """Endpoint to delete an automation by ID.

    Internal endpoint for add-on to trigger automation deletion.
    """

    url = "/api/hga/automation/{automation_id}"
    name = "api:hga:automation:delete"
    requires_auth = False  # Internal network only (add-on)

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    async def delete(self, request: web.Request, automation_id: str) -> web.Response:
        """Delete an automation by ID."""
        if not automation_id:
            return web.json_response({"error": "automation_id is required"}, status=400)

        try:
            success = await _delete_automation_by_id(self._hass, automation_id)
            if success:
                _LOGGER.info("Deleted automation %s via API", automation_id)
                return web.json_response({
                    "success": True,
                    "message": f"Automation {automation_id} deleted",
                })
            else:
                return web.json_response({
                    "success": False,
                    "error": f"Automation {automation_id} not found",
                }, status=404)
        except Exception as e:
            _LOGGER.exception("Failed to delete automation %s", automation_id)
            return web.json_response({"error": str(e)}, status=500)


class HGATimerCleanupView(HomeAssistantView):
    """Endpoint to clean up orphaned HGA Timer automations.

    Finds [HGA Timer] automations whose associated timers are not running
    (idle, paused, or not found) and deletes them.

    This is useful when timers are cancelled externally (via HA UI)
    without going through the cancel_timed_action tool.
    """

    url = "/api/hga/timer_cleanup"
    name = "api:hga:timer_cleanup"
    requires_auth = False  # Internal network only (add-on)

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    async def post(self, request: web.Request) -> web.Response:
        """Clean up orphaned timer automations."""
        try:
            result = await _cleanup_orphaned_timer_automations(self._hass)
            _LOGGER.info("Timer cleanup result: %s", result)
            return web.json_response(result)
        except Exception as e:
            _LOGGER.exception("Timer cleanup failed")
            return web.json_response({"error": str(e)}, status=500)


async def async_setup_entry(hass: HomeAssistant, entry: HGAConfigEntry) -> bool:
    """Set up Nexx Integration from a config entry."""
    _LOGGER.info("Setting up Nexx Integration")

    # Get configuration - check both options (from Configure UI) and data (from initial setup)
    addon_url = entry.options.get(CONF_ADDON_URL) or entry.data.get(CONF_ADDON_URL, DEFAULT_ADDON_URL)

    # Get or generate security credentials for instance isolation
    # This ensures workers can only process requests from their own HA instance
    import secrets
    import uuid

    instance_id = entry.data.get(CONF_INSTANCE_ID)
    instance_secret = entry.data.get(CONF_INSTANCE_SECRET)

    # Generate missing credentials
    needs_update = False
    if not instance_id:
        instance_id = str(uuid.uuid4())
        needs_update = True
        _LOGGER.info("Generated new instance_id for security isolation: %s", instance_id[:8])
    else:
        _LOGGER.info("Using existing instance_id: %s", instance_id[:8])

    if not instance_secret:
        # Generate a cryptographically secure random secret (64 hex chars = 256 bits)
        instance_secret = secrets.token_hex(32)
        needs_update = True
        _LOGGER.info("Generated new instance_secret for HMAC signatures")
    else:
        _LOGGER.info("Using existing instance_secret")

    # Persist credentials if any were generated
    if needs_update:
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_INSTANCE_ID: instance_id,
                CONF_INSTANCE_SECRET: instance_secret,
            },
        )

    # Create add-on client
    addon_client = AddonClient(addon_url)

    # Register tools endpoint FIRST (for add-on to fetch HA tools on-demand)
    # This must happen before the health check so LiveKit voice mode works
    # even if the HTTP add-on isn't reachable yet
    hass.http.register_view(HGAToolsView(hass, instance_id, instance_secret))
    _LOGGER.info("Registered tools endpoint at /api/hga/tools")

    # Verify add-on is reachable (for HTTP conversation mode)
    addon_reachable = await addon_client.health_check()
    if not addon_reachable:
        _LOGGER.warning(
            "HGA Add-on is not reachable at %s - HTTP conversation mode disabled, "
            "but tools endpoint is still available for LiveKit voice mode",
            addon_url,
        )

    # Store runtime data (even if add-on not reachable, for tool callbacks)
    entry.runtime_data = HGAData(
        addon_client=addon_client,
        instance_id=instance_id,
        instance_secret=instance_secret,
    )

    # Register webhook for tool callbacks
    hass.http.register_view(HGAToolCallbackView(hass, entry.runtime_data))
    _LOGGER.info("Registered tool callback webhook")

    # Register chat endpoint (direct API - bypasses HA conversation API)
    hass.http.register_view(HGAChatView(hass, entry.runtime_data))
    _LOGGER.info("Registered chat endpoint at /api/hga/chat")

    # Register timer cleanup endpoint
    hass.http.register_view(HGATimerCleanupView(hass))
    _LOGGER.info("Registered timer cleanup endpoint at /api/hga/timer_cleanup")

    # Register automation delete endpoint
    hass.http.register_view(HGADeleteAutomationView(hass))
    _LOGGER.info("Registered automation delete endpoint at /api/hga/automation/{id}")

    # Register voice session endpoint if LiveKit is configured
    # Check both options (from Configure UI) and data (from initial setup)
    livekit_url = entry.options.get(CONF_LIVEKIT_URL) or entry.data.get(CONF_LIVEKIT_URL)
    livekit_api_key = entry.options.get(CONF_LIVEKIT_API_KEY) or entry.data.get(CONF_LIVEKIT_API_KEY)
    livekit_api_secret = entry.options.get(CONF_LIVEKIT_API_SECRET) or entry.data.get(CONF_LIVEKIT_API_SECRET)

    _LOGGER.debug(
        "LiveKit config check: url=%s, key=%s, secret=%s",
        bool(livekit_url),
        bool(livekit_api_key),
        bool(livekit_api_secret),
    )

    if livekit_url and livekit_api_key and livekit_api_secret:
        hass.http.register_view(
            HGAVoiceSessionView(
                hass,
                entry.runtime_data,
                livekit_url,
                livekit_api_key,
                livekit_api_secret,
                instance_id,
                instance_secret,
            )
        )
        _LOGGER.info("Registered voice session endpoint (LiveKit enabled)")
    else:
        _LOGGER.info(
            "Voice session endpoint not registered (LiveKit not configured). "
            "Set livekit_url, livekit_api_key, and livekit_api_secret to enable."
        )

    # Register cleanup event listener for timer automations
    hass.bus.async_listen("hga_automation_cleanup", _create_automation_cleanup_handler(hass))
    _LOGGER.info("Registered automation cleanup event listener")

    # Initialize notification sensors for Flutter app (non-admin users can subscribe to state_changed)
    hass.states.async_set("sensor.nexx_automations_updated", "initialized", {"reason": "startup"})
    hass.states.async_set("sensor.nexx_scenes_updated", "initialized", {"reason": "startup"})
    _LOGGER.info("Initialized sensor.nexx_automations_updated and sensor.nexx_scenes_updated")

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _LOGGER.info("Nexx Integration setup complete")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HGAConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.info("Unloading Nexx Integration")

    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Close add-on client
    if entry.runtime_data:
        await entry.runtime_data.addon_client.close()

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
