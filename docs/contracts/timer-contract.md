# Timer contract (integration ↔ add-on ↔ app)

Version **1** (`nexx_timer: 1`). Owner: **nexx-integration** (it owns timers).
Pinned fixtures: `tests/fixtures/timer-contract.fixtures.json`, copied verbatim into
nexx-conversation `tests/fixtures/` and nexx-app `app/test/fixtures/`. A change to this file
changes the fixtures and all three repos together.

## What a timer is

A **timed action**: one or more devices, an operation, and a countdown. The integration keeps it
in its own HA storage (`.storage/nexx_integration.timers`) and shows it as one HA `timer` entity,
`timer.hga_<id>`, with `restore: true`. When the countdown ends the integration runs the end
operation, then removes the entity and the record. No `automations.yaml`, no fixed pool, no names
to parse.

## The record

| Field | Type | Meaning |
|---|---|---|
| `id` | string, 8 lowercase hex | Timer id. |
| `timer_entity_id` | string | Always `timer.hga_<id>`. |
| `name` | string, 1–100 chars | Display name, e.g. "Kitchen light for 10 min". Also the entity's `friendly_name`. |
| `mode` | `for_duration` \| `after_delay` | `for_duration`: act now, undo at the end. `after_delay`: act at the end. |
| `entity_ids` | list of 1–20 entity ids | Devices the timer acts on. |
| `start_action` | `turn_on` \| `turn_off` \| `toggle` \| `null` | Run when the timer is created. Always `null` for `after_delay`. |
| `end_action` | `turn_on` \| `turn_off` \| `toggle` | Run when the countdown ends. |
| `duration_seconds` | int, 1–86400 | Length asked for at creation (a whole float such as `90.0` is accepted on create). |
| `created_at` | ISO-8601 UTC | Creation time. |
| `state` | `active` \| `paused` | From the timer entity. |
| `finishes_at` | ISO-8601 UTC \| `null` | End time while active; `null` while paused. |
| `remaining_seconds` | int \| `null` | Seconds left while paused; `null` while active. |

Defaults on create: `for_duration` without `end_action` → the opposite of `action`
(`turn_on`↔`turn_off`, `toggle`→`toggle`). Duplicate `entity_ids` are dropped. `name` missing →
a plain English name from the entity id ("Kitchen for 10 min"); the add-on should pass the
name in the person's language.

Operations run as `homeassistant.turn_on` / `turn_off` / `toggle` on the entity ids, so every
domain those support works (covers open/close, switches, lights, fans, …).

## Add-on → integration (tool callback, privileged)

`POST /api/hga/tool_callback/{conversation_id}` with `{tool_name, tool_args}`, same auth and the
same `{success, data}` / `{success: false, error, code}` replies as every other primitive.

| `tool_name` | `tool_args` | `data` on success |
|---|---|---|
| `_timer_create` | `{mode, entity_ids, action, duration_seconds, end_action?, name?}` | `{timer: <record>, start_errors: [{entity_id, error}]}` |
| `_timer_list` | `{}` | `{timers: [<record>, …]}` (active and paused, oldest first) |
| `_timer_cancel` | exactly one of `{id}` or `{timer_entity_id}` | `{cancelled: <record>}` |

- `action` is the operation the person asked for: the `start_action` of a `for_duration` timer,
  the `end_action` of an `after_delay` one.
- `_timer_create` runs the `start_action` itself. Devices that fail are listed in `start_errors`;
  the timer still runs.
- Cancel never runs `end_action` (same as before).
- Error `code`s: `invalid_args`, `limit_reached` (50 timers at once, paused ones count), `not_found`,
  `timer_unavailable` (HA's timer component is not loaded).
- **Old integration:** an unknown `_timer_*` name answers HTTP 500 "Tool execution failed". The
  add-on then uses its old automation-based timers (for one release, then that code is removed).

## App ← integration (HA states, any logged-in user)

The app needs no new endpoint. It reads the timer entities it already gets over the HA websocket:

- Entity `timer.hga_<id>`, state `active` / `paused`, HA's own attributes (`duration`, `remaining`,
  `finishes_at`, `restore`, `editable: false`, `friendly_name` = `name`).
- Extra attributes: `nexx_timer: 1` (contract version; marks the entity as a timed action),
  `mode`, `entity_ids`, `start_action`, `end_action`.
- When a timer is created the integration sets `sensor.nexx_automations_updated` (state = time,
  attributes `{reason: "timer_created", timer_entity_id}`). The app re-reads its tracked `timer.*`
  ids when that sensor changes (it already does for automations), so the new entity is tracked.
- Paused: no `finishes_at`, `remaining` holds the time left. After a finish or cancel HA shows the
  entity `idle` for a moment before it is removed: ignore `idle` `nexx_timer` entities.

The app controls a timer with HA's own services on `timer.hga_<id>`:

| Person does | App calls | Integration then |
|---|---|---|
| Cancel | `timer.cancel` | drops the record and removes the entity (end action not run) |
| Pause / resume | `timer.pause` / `timer.start` | keeps the record (paused timers are never cleaned up) |
| Add or remove time | `timer.change` | follows the entity |
| Run it now | `timer.finish` | runs `end_action` now, then removes the timer |

**Old app:** it finds active `timer.hga*` entities and shows `friendly_name`, so countdowns keep
working. Its cancel button posts `tool_name: cancel_timed_action, tool_args: {timer_entity_id}` to
`tool_callback/flutter_cancel`; the integration treats that as `_timer_cancel` for a
`timer.hga_<8 hex>` entity, and as the legacy cancel (cancel the helper, delete its
`[HGA Timer` automation) for an old pool helper `timer.hga_1…5`.

## Restart and missed timers

- The integration re-adds every stored timer at start-up, after its listeners are in place, and
  HA restores it (`restore: true`). A timer that ended while HA was down finishes at start-up
  (HA fires `timer.finished` with the planned `finished_at`).
- If HA has no saved state for it (crash), the integration uses the record: time left → restart the
  countdown with what is left (paused → restart and pause again); time passed → treat as finished.
- A **late finish** (more than 30 min after the planned end): a `for_duration` end action still runs
  (it puts the devices back as they were); an `after_delay` one is skipped and logged
  `TIMER_MISSED <id>`. Then the timer is removed either way.

## Legacy (one release)

- `[HGA Timer:…]` automations already on a box keep working; the `hga_automation_cleanup` listener
  stays. At start-up and on `POST /api/hga/timer_cleanup` the integration removes timer
  automations (prefix `[HGA Timer`) whose timer is idle or missing. Paused is not an orphan.
- Helpers `timer.hga_1…5` are left alone (they are the user's storage helpers).
