# Timers owned by the integration (card #77, design A)

Owner decision 2026-12-24: **design A**. The integration owns timers. Contract:
`docs/contracts/timer-contract.md` (v1), fixtures `tests/fixtures/timer-contract.fixtures.json`.

## Problem (checked against `main`, 2026-12-24)

- The add-on uses a pool `timer.hga_1..5` that nobody creates (the test box has 2, made by hand,
  `restore: false`), plus a one-shot automation in `automations.yaml` per timer, linked only by its
  alias text. That text is parsed in the app, the integration and the add-on.
- Orphan cleanup looks for `[HGA Timer]`, current aliases are `[HGA Timer:…`, so it never matches;
  it also treats paused timers as orphans.
- The app's cancel posts `cancel_timed_action` to `tool_callback/flutter_cancel`, but the
  integration has no such primitive: the call falls through to HA's LLM API and fails.

## How the integration makes the timers

HA 2026.12.2 (`homeassistant/components/timer/__init__.py`) keeps its storage collection local to
`async_setup`: only `hass.data[DATA_TIMER] = TimerData(component, yaml_collection)` is reachable.
Options looked at:

1. **Add our own `Timer` entities to HA's timer component** (`hass.data[DATA_TIMER].component`,
   `Timer.from_yaml({id: "hga_<id>", name, duration, restore: True})` — `from_yaml` makes the
   entity id `timer.<config id>`, so the config id carries the `hga_` prefix — and a subclass
   that merges the contract attributes into `extra_state_attributes`). Real `timer.*` entities: HA's services, events, restore and the app's websocket
   work unchanged. The integration adds them in its own set-up, after its listeners, so a timer
   that ended during a restart can't fire before anyone listens. **Chosen.**
2. Create storage helpers through HA's `timer/create` websocket handler from inside HA. Needs a
   fake websocket connection; more private surface, and helpers restore before our listeners.
3. Our own countdown without timer entities. Drops "runs on HA timers" and the app's live countdown.

Option 1 uses HA internals (`DATA_TIMER`, `Timer`). Following the owner pattern from cfGmIWDA
("HA internal calls are acceptable when isolated in one module with version tests"), all of it
lives in one module (`core/timer_entities.py`), checked at set-up: if the timer component or
`DATA_TIMER` is missing, `_timer_create` answers `timer_unavailable` and nothing else breaks.
Manifest: `"dependencies"` gains `"timer"`.

## Pieces (integration)

- `core/timer_contract.py` (pure, chunk 1): record rules, create defaults, entity attributes,
  legacy cancel mapping.
- `core/timer_store.py`: `Store(hass, 1, "nexx_integration.timers")`, one record per timer, saved
  on every change.
- `core/timer_entities.py`: the only HA-internal code. Add/remove `timer.hga_<id>` entities,
  no unique_id, so nothing lands in the entity registry and a removed timer leaves nothing behind.
- `core/timer_service.py`: create (validate → store → entity → `timer.start` → start action),
  list, cancel; listeners for `timer.finished` (run the end action, apply the 30-min late rule,
  remove), `timer.cancelled` (remove), `timer.paused` / `timer.restarted` / `timer.changed`
  (update the record).
- Tool callback: `_timer_create`, `_timer_list`, `_timer_cancel`, and `cancel_timed_action` → cancel
  (contract entity) or legacy cancel (pool helper `timer.hga_1..5` + its automation).
- Device operations run as `homeassistant.turn_on/turn_off/toggle` (covers included; today's
  `<domain>.<action>` has no `cover.turn_off`).
- Legacy: fix the orphan prefix (`[HGA Timer`), paused is not an orphan, run the cleanup once at
  start-up. Keep the `hga_automation_cleanup` listener and `/api/hga/timer_cleanup` for one release.

## Add-on

`create_timed_action`, `list_active_timers`, `cancel_timed_action` call the three primitives.
The verifier keeps wrapping `create_timed_action`. Tool text: no "maximum 5", cancel takes the
timer id or entity id. On an unknown primitive (older integration) the old automation code runs;
that code is removed in a later release.

## App

Timers = entities with `nexx_timer` in the entity store (no alias parsing). Cancel = `timer.cancel`.
Keep the old alias-based reading for one release (boxes with an older integration).
nexx-api's call to `/api/hga/timer_cleanup` stays harmless; removed with the legacy code.

## Decisions taken alone

- Limit 50 timers at once (`limit_reached`), up to 24 h, up to 20 devices: sanity caps, easy to change.
- Late finish rule (30 min): `for_duration` end actions always run (they undo, e.g. a heater left
  on); `after_delay` actions more than 30 min late are skipped and logged `TIMER_MISSED`.
- Entity ids `timer.hga_<8 hex>`: the app already on phones shows them without an update.
- No new HTTP endpoints for the app: the entities carry everything; HA's timer services control them.

## Security / privacy

Timer entities are visible to every HA user, like all states. Creating and cancelling grant nothing
beyond device control the user already has. Records hold entity ids and a name only, no user ids.
Public repo: fixtures use generic names.

## Testing

Pure tests for the contract and service logic (fake hass). On the box (dev tags): spoken
"…for 2 minutes" / "…in 2 minutes" on the Voice PE, 6 timers at once, HA restart mid-timer, app
countdown + cancel, legacy orphan removed. Journal every HA change; no test timers left.
