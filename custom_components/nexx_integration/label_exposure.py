"""Keep HA's "conversation"-assistant exposure mirrored to the EXPOSE_LABEL label.

Every LLMContext in this integration is built with assistant=conversation.DOMAIN,
and HA gates both the api_prompt (homeassistant/components/homeassistant/llm.py)
and tool execution (helpers/intent.py async_match_targets) on that assistant's
exposure. So making the "conversation" exposure equal the labeled set scopes the
assistant to labeled entities with no change to any LLM call site.
"""
from __future__ import annotations

import logging

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.homeassistant.exposed_entities import (
    async_expose_entity,
    async_should_expose,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, label_registry as lr
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, EXPOSE_LABEL
from .exposure_plan import plan_exposure_changes

_LOGGER = logging.getLogger(__name__)
_DEBOUNCE_SECONDS = 1.0


@callback
def resolve_labeled_entities(hass: HomeAssistant) -> set[str] | None:
    """Entity IDs whose own labels include EXPOSE_LABEL, or None if the label
    does not exist in the label registry."""
    label = lr.async_get(hass).async_get_label_by_name(EXPOSE_LABEL)
    if label is None:
        return None
    label_id = label.label_id
    ent_reg = er.async_get(hass)
    return {
        entry.entity_id
        for entry in ent_reg.entities.values()
        if label_id in entry.labels
    }


@callback
def reconcile_exposure(hass: HomeAssistant) -> None:
    """Set "conversation" exposure equal to the labeled set (applies diffs only)."""
    labeled = resolve_labeled_entities(hass)
    if labeled is None:
        _LOGGER.warning(
            "Label %r not found; skipping Assist exposure reconcile", EXPOSE_LABEL
        )
        return

    ent_reg = er.async_get(hass)
    all_ids = list(ent_reg.entities.keys())

    def _current(entity_id: str) -> bool:
        try:
            return async_should_expose(hass, CONVERSATION_DOMAIN, entity_id)
        except KeyError:
            # exposed_entities store not initialized yet — treat as not exposed
            return False

    changes = plan_exposure_changes(all_ids, labeled, _current)
    for entity_id, should in changes:
        try:
            async_expose_entity(hass, CONVERSATION_DOMAIN, entity_id, should)
        except Exception:  # noqa: BLE001 — one bad entity must not abort the reconcile
            _LOGGER.exception("Failed to set exposure for %s", entity_id)

    _LOGGER.info(
        "Assist exposure reconcile: %d changed, %d labeled of %d entities",
        len(changes),
        len(labeled),
        len(all_ids),
    )


@callback
def setup_label_exposure(hass: HomeAssistant, entry) -> None:
    """Wire the label->exposure reconcile: initial run + live resync + service."""
    _debounce_cancel: list = []

    @callback
    def _reconcile_now(*_: object) -> None:
        reconcile_exposure(hass)

    @callback
    def _debounced(*_: object) -> None:
        while _debounce_cancel:
            _debounce_cancel.pop()()
        _debounce_cancel.append(
            async_call_later(hass, _DEBOUNCE_SECONDS, _reconcile_now)
        )

    # Initial reconcile: run now if HA is already running, else after start
    # (so the exposed_entities store, owned by the `homeassistant` integration,
    # is initialized).
    if hass.state is CoreState.running:
        reconcile_exposure(hass)
    else:
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _reconcile_now)
        )

    # Live resync on entity/label registry changes (debounced).
    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _debounced)
    )
    entry.async_on_unload(
        hass.bus.async_listen(lr.EVENT_LABEL_REGISTRY_UPDATED, _debounced)
    )

    # Manual on-demand resync service.
    async def _handle_resync(call) -> None:
        reconcile_exposure(hass)

    hass.services.async_register(DOMAIN, "resync_exposure", _handle_resync)
    entry.async_on_unload(
        lambda: hass.services.async_remove(DOMAIN, "resync_exposure")
    )
