"""Intents this integration adds to Home Assistant.

HA's own climate intents can set a temperature (and a fan mode, which HA keeps
out of the AI tools), but nothing sets the HVAC mode: "put the Batcave on heat"
had no tool, and the AI fell back to setting a temperature on a unit that was
off. NexxClimateSetHvacMode fills that gap. llm.py offers it to the AI as a
tool; it only acts on climate entities exposed to the assistant that asks.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, intent

from .climate_mode import resolve_hvac_mode
from .const import DOMAIN

try:  # HA >= 2026.9 validates slots with probatio
    import probatio as _schema
except (ImportError, RuntimeError):  # older HA: voluptuous
    import voluptuous as _schema

_LOGGER = logging.getLogger(__name__)

INTENT_SET_HVAC_MODE = "NexxClimateSetHvacMode"
CLIMATE_DOMAIN = "climate"

_REGISTERED_KEY = "intents_registered"


def async_register_intents(hass: HomeAssistant) -> None:
    """Register the intents once per HA process (a reload must not re-register)."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get(_REGISTERED_KEY):
        return
    intent.async_register(hass, SetHvacModeIntent())
    domain_data[_REGISTERED_KEY] = True


class SetHvacModeIntent(intent.IntentHandler):
    """Set the HVAC mode (heat, cool, dry, fan only, auto, off) of one climate entity."""

    intent_type = INTENT_SET_HVAC_MODE
    description = (
        "Sets the mode of an air conditioner, heat pump or thermostat: heat, "
        "cool, dry, fan_only, auto, heat_cool, or off. Use it to switch a "
        "climate device on in a given mode (e.g. 'put the office AC on "
        "heat') or to change its mode."
    )
    slot_schema = {
        _schema.Required("hvac_mode"): intent.non_empty_string,
        _schema.Optional("area"): intent.non_empty_string,
        _schema.Optional("name"): intent.non_empty_string,
        _schema.Optional("floor"): intent.non_empty_string,
        _schema.Optional("preferred_area_id"): cv.string,
        _schema.Optional("preferred_floor_id"): cv.string,
    }
    platforms = {CLIMATE_DOMAIN}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        hass = intent_obj.hass
        slots = self.async_validate_slots(intent_obj.slots)
        requested: str = slots["hvac_mode"]["value"]

        match_constraints = intent.MatchTargetsConstraints(
            name=slots.get("name", {}).get("value"),
            area_name=slots.get("area", {}).get("value"),
            floor_name=slots.get("floor", {}).get("value"),
            domains=[CLIMATE_DOMAIN],
            assistant=intent_obj.assistant,
            single_target=True,
        )
        match_preferences = intent.MatchTargetsPreferences(
            area_id=slots.get("preferred_area_id", {}).get("value"),
            floor_id=slots.get("preferred_floor_id", {}).get("value"),
        )
        match_result = intent.async_match_targets(
            hass, match_constraints, match_preferences
        )
        if not match_result.is_match:
            raise intent.MatchFailedError(
                result=match_result, constraints=match_constraints
            )

        assert match_result.states
        climate_state = match_result.states[0]
        available = climate_state.attributes.get("hvac_modes") or []
        hvac_mode = resolve_hvac_mode(requested, available)
        if hvac_mode is None:
            raise intent.IntentHandleError(
                f"{climate_state.name} has no mode '{requested}'. "
                f"Its modes are: {', '.join(available) or 'none'}"
            )

        await hass.services.async_call(
            CLIMATE_DOMAIN,
            "set_hvac_mode",
            service_data={"hvac_mode": hvac_mode},
            target={"entity_id": climate_state.entity_id},
            blocking=True,
            context=intent_obj.context,
        )
        _LOGGER.debug(
            "%s: %s -> %s", INTENT_SET_HVAC_MODE, climate_state.entity_id, hvac_mode
        )

        response = intent_obj.create_response()
        response.async_set_results(
            success_results=[
                intent.IntentResponseTarget(
                    type=intent.IntentResponseTargetType.ENTITY,
                    name=climate_state.name,
                    id=climate_state.entity_id,
                )
            ]
        )
        response.async_set_states(matched_states=[climate_state])
        return response
