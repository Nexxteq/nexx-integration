# Floor Context Injection — Design

**Date:** 2026-09-09
**Repo:** nexxteq-integration
**Branch:** feat/floor-context

## Problem

The conversation agent receives HA's Assist `api_prompt`, which lists each exposed
entity as `name` + `domain` + `area`. It has **no floor hierarchy** — the agent
cannot reason about which areas belong to which floor (e.g. "turn off everything
upstairs", "is anything on downstairs"). HA's floor registry knows this; the agent
never sees it.

## Goal

Enrich the `api_prompt` with a compact, human-readable floor→area map so the agent
knows the home's floors and which areas sit on each floor. Include **all** floors
and areas (regardless of entity exposure); group areas with no floor under an
explicit "No floor assigned" heading.

## Scope decisions (settled)

- **Coverage:** all floors and all areas from the registries, not just exposed ones.
  The entity list already reflects exposure; the floor map is spatial context.
- **Floorless areas:** grouped under a "No floor assigned" heading, listed last.
- **Placement:** injected in the **integration** (only place with registry access),
  appended **after** the full `api_prompt` at all three call sites.
- **No floors defined:** the block is floor-centric, so if the registry has no
  floors at all, append nothing (return `""`) — the entity list already carries
  area info. Keeps the prompt byte-stable for homes that don't use floors.

## Architecture

The add-on receives `api_prompt` as an opaque string and has no access to HA's
registries, so all logic lives in the integration.

Two modules, mirroring the `exposure_plan.py` (pure) / `label_exposure.py`
(HA-importing) split:

`floor_plan.py` — **pure, no HA imports** (loaded by file path in unit tests):

- `format_floor_map(ordered_floors, unassigned) -> str`
  Takes already-sorted plain data — `ordered_floors` is a list of
  `(floor_name, [area_name, ...])`, `unassigned` is `[area_name, ...]` — and
  returns the text block. Skips any floor with an empty area list. Returns `""`
  when there are no floors and no unassigned areas.

`floor_context.py` — **HA-importing wrapper**:

- `build_floor_map_block(hass) -> str`
  Reads `floor_registry` + `area_registry`. If no floors are defined, returns
  `""`. Otherwise groups areas by `floor_id`, orders floors by `level` then name,
  sorts areas by name, collects floorless areas as `unassigned`, and delegates to
  `format_floor_map`. Fail-soft: any exception returns `""`.
- `enrich_api_prompt(hass, base_prompt) -> str`
  Thin wrapper: returns `base_prompt` unchanged if the block is empty, else
  `base_prompt + "\n\n" + block`. Single seam so the append logic is not repeated.

### Call sites (all read `llm_api.api_prompt` today)

- `conversation.py:166` (text path) → wrap with `enrich_api_prompt`
- `__init__.py:293` (tools endpoint / add-on pull) → wrap
- `__init__.py:630` (voice path) → wrap

## Data flow / prompt position

Order the agent sees: instructions → entity `Static Context` (name/domain/area) →
floor map. The floor map acts as the index tying areas together, and reads
naturally right after the entity list introduces the areas.

Caching: the block changes only when a floor/area is added or renamed — effectively
static across normal requests — and is appended at the end of the already
per-home `api_prompt`, so OpenAI prefix caching is unaffected.

## Output format

```
Home layout — floors and the areas on each floor:
- Ground Floor:
    - Kitchen
    - Living Room
- Basement:
    - Batcave
- No floor assigned:
    - Backyard
    - Front Yard
Not every area contains a controllable device; rely on the device list above for what you can actually control.
```

- Floors ordered by `level` (int), then name. Areas within a floor sorted by name.
- The trailing guard-rail line prevents the agent from assuming controllable
  devices exist in areas that appear on the map but have no exposed entity.
- Area names use `area.name` and floor names use `floor.name`, matching the area
  strings already present in the entity list so the agent can join
  "Kitchen Lights → Kitchen → Ground Floor" itself.

## Error handling

- Registry reads wrapped in `try/except`; failure returns `""` (append nothing),
  matching the existing fail-soft posture around `async_get_api`.
- No floors defined → `""`.
- Area whose `floor_id` points at a missing/deleted floor → treated as unassigned.

## Testing

Unit tests (pure `format_floor_map`, no HA required):

- Multiple floors ordered by `level`; areas sorted by name.
- Floorless areas collected under "No floor assigned", listed last.
- Empty home (no floors, no areas) → `""`.
- Area with `floor_id` not matching any floor → unassigned group.
- Single floor, no unassigned → no "No floor assigned" heading.

The `hass`-reading `build_floor_map_block` and the three wrapped call sites are
verified manually on the live HA instance.

## Out of scope

- Changing exposure logic (label-driven exposure is unchanged).
- Per-entity floor annotations in the entity list (area is sufficient to join).
- Any add-on-side changes (the add-on consumes the enriched string as-is).
