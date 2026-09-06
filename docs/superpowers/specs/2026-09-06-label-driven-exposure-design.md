# Label-driven Assist Exposure — Design

**Date:** 2026-09-06
**Status:** Approved (design); pending spec review
**Component:** `nexxteq-integration`
**Implementation branch:** create a fresh feature branch off the intended base (do NOT build on `perf/timing-on-pre-pr7-baseline`).

## Goal

Make the entities the Nexx assistant can see and act on come from a single label,
`nexxteq_expose`, instead of whatever happens to be exposed to Home Assistant's
"Assist" setting. An entity carrying the label is available to the assistant;
an entity without it is not.

## Background

Every LLM path in the integration builds its entity context and executes tool
calls through Home Assistant's built-in Assist LLM API:

- `conversation.py:150`, `__init__.py:566` (chat), `__init__.py:261` (tools pull)
  call `llm.async_get_api(hass, "assist", llm_context)` and forward
  `llm_api.api_prompt` + `llm_api.tools`.
- Tool execution runs through `llm_api.async_call_tool(...)`
  (`__init__.py:410`).

Both the prompt and execution are gated by **entity exposure** for the assistant
identified by `LLMContext.assistant`. The integration already constructs every
`LLMContext` with `assistant=conversation.DOMAIN` (== `"conversation"`) at
`conversation.py:146` and `__init__.py:256,384,562`.

Verified against Home Assistant `dev` source:
- `homeassistant/components/homeassistant/exposed_entities.py` —
  `async_expose_entity(hass, assistant, entity_id, should_expose)` and
  `async_should_expose(hass, assistant, entity_id)` are public, synchronous
  `@callback` helpers that persist to HA storage.
- `homeassistant/components/homeassistant/llm.py:async_get_exposed_entities`
  filters the api_prompt by `async_should_expose(hass, llm_context.assistant, …)`.
- `homeassistant/helpers/intent.py:async_match_targets` filters actionable
  targets by the same exposure when `constraints.assistant` is set (reached via
  `IntentTool` in `homeassistant/helpers/llm.py`). So exposure gates **both**
  what the model sees and what it can do.
- `homeassistant/helpers/entity_registry.py` — `RegistryEntry.labels: set[str]`
  holds an entity's own label IDs.
- `homeassistant/helpers/label_registry.py` — `async_get(hass)` +
  `async_get_label_by_name(name) -> LabelEntry | None` (`.label_id`).
- Registry-change events exist: `EVENT_ENTITY_REGISTRY_UPDATED`,
  `EVENT_LABEL_REGISTRY_UPDATED`.

Consequence: because the integration already passes `assistant="conversation"`,
keeping the `"conversation"` exposure set equal to the labeled set makes both the
prompt and execution follow the label with **no change to any LLM call site**.

## Design decisions (settled during brainstorming)

1. **Mechanism: label drives HA exposure.** Reconcile HA's `"conversation"`
   exposure to mirror the `nexxteq_expose` label. We do not rebuild the
   api_prompt or the execution path ourselves — HA already derives both from
   exposure, so this is the smallest change that makes both halves obey the
   label. (Rebuilding the prompt alone would leave execution gated by exposure —
   strictly more work for a partial result.)
2. **Native intent pre-pass is out of scope.** The system is assumed to no longer
   rely on HA's internal intent matching; this design only concerns the cloud
   path's entity set. If the native pre-pass remains in code, syncing exposure
   keeps it consistent for free, but that is incidental, not a goal here.
3. **Entity-level labels only.** An entity is included iff the **entity itself**
   carries the label (`label_id in RegistryEntry.labels`). No device/area
   inheritance. (Inheritance via `helpers/target` is available and cheap, but the
   user manages entities individually; excluded as YAGNI.)
4. **Authoritative reconcile.** The label is the single source of truth. Every
   entity's `"conversation"` exposure is set to `entity ∈ labeled`. Entities
   without the label are explicitly **unexposed**. Nexx owns this setting; a
   manual UI toggle is overwritten on the next reconcile (last-writer-wins on the
   shared exposure store — expected).
5. **Fail-safe on a missing label.** If the `nexxteq_expose` label does not exist
   in the label registry, log a warning and do nothing (never wipe exposure).

## Architecture

```
nexxteq-integration/
  const.py               # + EXPOSE_LABEL = "nexxteq_expose"
  label_exposure.py      # NEW: resolution + reconcile + event wiring
  __init__.py            # call setup_label_exposure() in async_setup_entry
  manifest.json          # + "after_dependencies": ["homeassistant"]
```

### `label_exposure.py`

Three responsibilities, kept as separate testable units.

**1. Resolve the labeled entity set (pure-ish, no writes):**
```python
def resolve_labeled_entities(hass) -> set[str] | None:
    """Entity IDs whose OWN labels include `nexxteq_expose`.

    Returns None if the label does not exist (caller skips the reconcile).
    """
    label = lr.async_get(hass).async_get_label_by_name(EXPOSE_LABEL)
    if label is None:
        return None
    label_id = label.label_id
    ent_reg = er.async_get(hass)
    return {e.entity_id for e in ent_reg.entities.values() if label_id in e.labels}
```

**2. Compute the reconcile plan (pure — the unit-tested core):**
```python
def plan_exposure_changes(
    all_entity_ids: list[str],
    labeled: set[str],
    current_exposed: Callable[[str], bool],
) -> list[tuple[str, bool]]:
    """Return [(entity_id, should_expose)] ONLY for entities whose current
    exposure differs from desired (desired = entity in `labeled`)."""
    changes = []
    for eid in all_entity_ids:
        desired = eid in labeled
        if current_exposed(eid) != desired:
            changes.append((eid, desired))
    return changes
```

**3. Apply + wire (side-effecting):**
```python
@callback
def reconcile_exposure(hass) -> None:
    labeled = resolve_labeled_entities(hass)
    if labeled is None:
        _LOGGER.warning("Label %r not found; skipping exposure reconcile", EXPOSE_LABEL)
        return
    ent_reg = er.async_get(hass)
    all_ids = list(ent_reg.entities.keys())
    changes = plan_exposure_changes(
        all_ids, labeled,
        lambda eid: async_should_expose(hass, CONVERSATION_DOMAIN, eid),
    )
    for entity_id, should in changes:
        async_expose_entity(hass, CONVERSATION_DOMAIN, entity_id, should)
    _LOGGER.info("Exposure reconcile: %d changed, %d labeled", len(changes), len(labeled))
```

Wiring (called once from `async_setup_entry`):
```python
def setup_label_exposure(hass, entry) -> None:
    # Reconcile now if HA has started; otherwise defer to EVENT_HOMEASSISTANT_STARTED
    # so hass.data[DATA_EXPOSED_ENTITIES] (owned by the `homeassistant` integration)
    # is initialized. Guard the read defensively regardless.
    # Subscribe (debounced ~1s) to keep in sync:
    for event in (EVENT_ENTITY_REGISTRY_UPDATED, EVENT_LABEL_REGISTRY_UPDATED):
        entry.async_on_unload(hass.bus.async_listen(event, _debounced_reconcile))
    # Register a manual service `nexx_integration.resync_exposure`.
```

## Data flow

1. Integration setup → `setup_label_exposure` → initial `reconcile_exposure`
   (deferred to `EVENT_HOMEASSISTANT_STARTED` if HA is still starting).
2. A label or entity-registry change fires → debounced `reconcile_exposure`.
3. `reconcile_exposure` sets `"conversation"` exposure = labeled set (diff only).
4. Next conversation turn: existing code calls
   `llm.async_get_api(hass, "assist", LLMContext(assistant="conversation", …))`;
   HA emits an api_prompt + tools scoped to the labeled entities, and
   `async_call_tool` can only act on them. No integration LLM code changed.

## Error handling

- **Missing label:** log a warning, skip the reconcile (decision 5).
- **Exposure store not ready** (`DATA_EXPOSED_ENTITIES` KeyError — the
  `homeassistant` integration not yet set up): defer the initial reconcile to
  `EVENT_HOMEASSISTANT_STARTED`, and wrap reads in a try/except that logs and
  no-ops so a race never raises.
- **Per-entity write failure:** log and continue; one bad entity must not abort
  the whole reconcile.
- All listeners registered via `entry.async_on_unload` so they detach on unload.

## Testing

The integration currently has **no test harness**. Keep the logic testable
without one by isolating the pure core:

- **Unit (no HA):** `plan_exposure_changes` — desired vs current diffing, incl.
  labeled→expose, unlabeled→unexpose, and no-op when already correct. Pass a
  plain `current_exposed` callable and entity-id list; assert the returned change
  list. This needs no Home Assistant import.
- **Resolution (light fake):** `resolve_labeled_entities` with a minimal fake
  `hass` exposing stub label + entity registries (dicts), covering: label
  present with N labeled entities, and label absent → `None`.
- **Live wiring (manual):** initial reconcile on startup, event-driven resync,
  and the `resync_exposure` service verified on the real HA instance — same
  posture as the `nexxteq-addon` sandbox (real-HA runs stay manual).

If a harness is added later, `pytest-homeassistant-custom-component` is the
standard choice; not required for v1.

## Out of scope (YAGNI for v1)

- Device/area label inheritance (decision 3).
- Rebuilding the api_prompt or execution path in the integration.
- Native intent pre-pass changes (decision 2).
- A config-flow toggle for the label name (hardcode `nexxteq_expose` in v1).
- Exposure for other assistants (`cloud.alexa`, `cloud.google_assistant`).

## Open finetuning items (may evolve during build)

- Debounce interval for the registry-event reconcile (start ~1s).
- Whether to also reconcile on `EVENT_DEVICE_REGISTRY_UPDATED` /
  area updates (only relevant if inheritance is added later — skip for v1).
- Whether the initial reconcile should run on every `async_setup_entry` or only
  when the label/registry changed since last run (v1: always, it's a cheap diff).
