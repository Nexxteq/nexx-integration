# Feature plan: timers owned by the integration (card #77, fzIsVKYO)

Card: https://trello.com/c/fzIsVKYO · Spec: `docs/superpowers/specs/2026-12-24-fzIsVKYO-timers-design.md`
· Contract: `docs/contracts/timer-contract.md` · Branch per repo: `thomas/fzIsVKYO-timers`

## Chunks (in order)

### 1. Contract (nexx-integration)
Scope: contract doc v1, pinned fixtures, pure `core/timer_contract.py` + `tests/test_timer_contract.py`, spec.
status: done; waiting for owner (contract review)

### 2. Integration: timer store, entities, service, tool callback, legacy fixes (nexx-integration)
Scope: `core/timer_store.py`, `core/timer_entities.py`, `core/timer_service.py`; primitives
`_timer_create/_timer_list/_timer_cancel` + `cancel_timed_action`; start-up re-add + reconcile;
orphan-prefix fix, paused ≠ orphan, start-up cleanup; manifest `timer` dependency. Tests with a fake
hass. Box: dev tag, create/cancel through the tool callback, restart mid-timer, old app countdown.
status: done (code + review + real-HA 2026.12.2 smoke); on the box: v1.7.0-dev.77.2

### 3. Add-on: tools on the new primitives (nexx-conversation)
Scope: `core/ha_tools.py` timer tools call the primitives, fall back to the old code on an unknown
primitive; tool descriptions (no 5 cap); copy the fixtures, pin them in a test. Box: spoken
"for 2 minutes" / "in 2 minutes" on the Voice PE (Local fallback pipeline), 6 timers at once.
status: done (code + review); box test with chunk 5

### 4. App: read timer entities (nexx-app)
Scope: timers from entities with `nexx_timer`; cancel with `timer.cancel`; keep the alias reading
for one release; copy the fixtures, pin them in a test. Simulator screenshots of the countdown.
status: done (code); simulator check with chunk 5

### 5. End to end on the box
Integration → add-on → app on the box; full proof list from the card; legacy orphan cleaned.
status: not started

## Progress log
- 2026-12-24 chunk 1 done: contract v1 + fixtures + `core/timer_contract.py` (41 tests), full
  suite 309 passed / 3 skipped on Python 3.13 (CI's). Code review fixed (strict paused/active
  fields, cancel args, legacy cancel route, `homeassistant.*` operations, paused entity fixture).
  Waiting for the owner's review of the contract.
- 2026-12-24 chunk 2 done: TimerManager/store/entities/legacy; review fixes (one manager per reload,
  start-up finishes wait for HA started). Real HA 2026.12.2 smoke all green. On the box
  (v1.7.0-dev.77.1): start-up cleanup deleted the owner's orphan [HGA Timer:timer.hga_1] automation.
  Added: integration bumps sensor.nexx_automations_updated on create (apps re-read timer ids).
- 2026-12-24 chunk 3 done (nexx-conversation thomas/fzIsVKYO-timers, v2.9.0-dev.77.1): tools on
  the primitives, legacy fallback; verifier now allows cover timers.
- 2026-12-24 chunk 4 done (nexx-app thomas/fzIsVKYO-timers): contract timers from entities, cancel
  with timer.cancel; 1865 app tests pass.
