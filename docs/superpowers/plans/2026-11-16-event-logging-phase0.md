# Event logging phase 0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the history leak and the wrong "yesterday" window, make every Nexx action path record which person acted, and measure real event volume and context fields before the archive is built.

**Architecture:**
- **Integration (inside HA Core):**
  - filters history by HA's assistant exposure and accepts a real start/end;
  - builds the chat/voice LLM context from the authenticated user;
  - passes the conversation's context to `call_service` and to a new `_process_intent` primitive.
- **Add-on:**
  - resolves history names among exposed entities only, sends the model's local times unchanged, and shows change times in the house's time zone;
  - routes Jev's HA call through `_process_intent`, falling back to today's Supervisor path only on an old integration.
- **nexx-api:** fires `nexx_scene_triggered` before a scene runs.
- **Measurement:** two read-only scripts outside the repos.

**Tech Stack:** Python 3.12 (HA custom integration, FastAPI add-on, pytest), TypeScript/Fastify + vitest (nexx-api), HA REST API.

**Spec:** `docs/superpowers/specs/2026-11-16-event-logging-phase0-design.md` (this worktree, commit `2966a8c`). Read it before any task.

## Global Constraints

- **Branches and worktrees.** Branch `feat/event-logging-phase0` in each repo, created from `origin/staging`. Worktrees:
  - `ESTAGIO/nexx-integration-phase0` (exists);
  - `ESTAGIO/nexx-conversation-phase0`;
  - `ESTAGIO/nexx-api-phase0`.
- **No push, no PR.** Commit locally only. Every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Integration tests:** run from `tests/` with the add-on's venv, because the integration's own `.venv` has no PyYAML:
  - `cd tests && /home/tomas/Secretária/ESTAGIO/nexx-conversation/.venv/bin/python -m pytest -q -p no:cacheprovider <files>`;
  - every new test module starts with `import ha_stubs; ha_stubs.install()` (plus `phase0_stubs`, Task 1) before importing integration code.
- **Add-on tests:** from the add-on worktree, `../nexx-conversation/.venv/bin/python -m pytest -q <files>`.
- **nexx-api tests:** `npx vitest run <files>`.
- **Exposure rule:** `async_should_expose(hass, "conversation", entity_id)`. A `KeyError` counts as not exposed.
- **Non-exposed history error text, exact:** `history not available for one or more requested entities`. It must not contain any entity id or name.
- **Old-integration markers, exact substrings:** `Tool execution failed` and `Failed to create LLM context`. Only these trigger Jev's fallback to the Supervisor path.
- **Scene event name** `nexx_scene_triggered`, data keys `scene_id`, `scene_name`, `user_id`, `entity_ids`.
- **Never print a token.** Token files are read, never echoed or logged.
- **No write to the showroom,** of any kind.
- **Versions:** integration `manifest.json` `1.3.1` → `1.3.2`; add-on `config.yaml` `2.4.7` → `2.4.8`. Bump each in the last task that touches that repo.

## Review Focus

1. **A mixed request with one exposed and one hidden entity must be refused as a whole.** The old add-on must never get a partial answer that implies "no activity" for the hidden one. (Task 1 test `test_mixed_request_is_refused_whole`.)
2. **A model-supplied offset that disagrees with the house zone, like the schema's old `-0700` example, is honoured as given.** The schema no longer suggests an offset. (Task 2 `test_aware_times_are_converted_not_relabelled`; Task 5 `test_schema_examples_have_no_offset`.)
3. **A timeout or 5xx on `_process_intent` from a new integration must never fall back to the Supervisor path,** because the command may already have run. (Task 7 `test_timeout_is_a_miss_not_a_fallback`, `test_primitive_failed_is_a_miss`.)
4. **When `fireEvent` throws or returns non-OK, the scene still runs and the response is unchanged.** (Task 9 `fires event before the first service call and survives a failing fireEvent`.)
5. **A conversation with no registered `llm_api` (agents-playground, expired session) still executes `call_service` and `_process_intent`,** with a fresh empty context, exactly as today. (Task 3 `test_unregistered_conversation_gets_no_context`; Task 4 `test_no_context_uses_empty_context`.)

---

### Task 1: Integration test harness and history exposure filter

**Files:**
- Create: `tests/conftest.py`, `tests/ha_stubs.py`. Copy them **byte-for-byte** from `nexx-integration-automation-builder@40f4d51` (`git -C ../nexx-integration-automation-builder show 40f4d51:tests/conftest.py`), so the future merge with PR #19 is clean.
- Create: `tests/phase0_stubs.py`. It adds what phase 0 imports beyond `ha_stubs`, without editing `ha_stubs.py`:
  - module `homeassistant.components.homeassistant.exposed_entities` with `async_should_expose`;
  - `homeassistant.core.Context`, a small class with `user_id`, `parent_id` and `id`;
  - `homeassistant.components.conversation.async_converse` and `HOME_ASSISTANT_AGENT = "conversation.home_assistant"`;
  - `homeassistant.util.dt.utcnow`, `get_time_zone` (zoneinfo-backed) and `as_utc`.
- Modify: `core/ha_primitives.py`, `get_states` (≈80-115) and `query_history` (≈381-438).
- Test: `tests/test_history_exposure.py`.

**Interfaces:**
- Produces:
  - `_is_exposed(hass, entity_id: str) -> bool` in `core/ha_primitives.py`;
  - `get_states` honours `tool_args["exposed_only"] is True`;
  - `query_history` returns `{"success": False, "error": "history not available for one or more requested entities"}` when any id is not exposed.

- [ ] **Step 1:** Create the worktrees for Tasks 5–9 now, so every repo starts from the same staging snapshot:
  - `git -C ../nexx-conversation worktree add ../nexx-conversation-phase0 -b feat/event-logging-phase0 origin/staging`
  - `git -C ../nexx-api worktree add ../nexx-api-phase0 -b feat/event-logging-phase0 origin/staging`
  - `cd ../nexx-api-phase0 && npm ci --no-audit --no-fund` (the lockfile differs from `main`'s, so don't symlink).
- [ ] **Step 2:** Copy `conftest.py` and `ha_stubs.py`. Write `phase0_stubs.py` with `install()`, which calls `ha_stubs.install()` first and is idempotent.
- [ ] **Step 3: Write failing tests** in `tests/test_history_exposure.py`. They use a fake hass whose states and exposure map are dicts, and patch `async_should_expose` and the recorder call.
  - `test_query_history_refuses_hidden_entity`: an `entity_ids` list with one hidden id → `success is False`, error equals the exact text, and the hidden id is not in `str(result)`.
  - `test_mixed_request_is_refused_whole`: `["light.exposed", "light.hidden"]` → same error, and the recorder is never called.
  - `test_exposure_keyerror_counts_as_hidden`: `async_should_expose` raising `KeyError` → refused.
  - `test_exposed_only_states_filters`: `get_states({"entity_ids": [], "exposed_only": True})` returns only the exposed ids.
  - `test_get_states_default_unchanged`: without the flag, all states are returned, as today.
- [ ] **Step 4:** Run the tests and confirm they fail.
- [ ] **Step 5: Implement.**
  - `_is_exposed` wraps `async_should_expose(hass, CONVERSATION_DOMAIN, entity_id)` and treats `KeyError` as `False`.
  - Check exposure in `query_history` before opening the recorder session.
  - Filter `get_states` only when `exposed_only` is set.
- [ ] **Step 6:** Run `test_history_exposure.py` plus the existing `test_get_states_json_safe.py`. Expected: all pass.
- [ ] **Step 7:** Commit: `fix(history): only exposed entities in the history primitive`.

### Task 2: Integration history window (start/end in the house time zone)

**Files:**
- Modify: `core/ha_primitives.py` (`query_history`).
- Test: `tests/test_history_window.py`.

**Interfaces:**
- Produces:
  - `_history_window(tool_args: dict, tz: tzinfo, now: datetime) -> tuple[datetime, datetime]` (UTC-aware results; pure);
  - `query_history` returns the top-level `"window": {"start": <iso local>, "end": <iso local>, "time_zone": hass.config.time_zone}` next to `success`;
  - `data` keeps exactly today's shape.
- Consumes: Task 1's exposure check (runs first).

- [ ] **Step 1: Write failing tests** (zone `Europe/Lisbon`):
  - `test_naive_times_are_house_local`: `start_time="2026-07-14T00:00:00"`, `end_time="2026-07-15T00:00:00"` → `(2026-07-13T23:00Z, 2026-07-14T23:00Z)`.
  - `test_aware_times_are_converted_not_relabelled`: `"2026-07-14T00:00:00-07:00"` → start `2026-07-14T07:00Z`.
  - `test_yesterday_across_fall_back_is_25h`: start `2026-10-25T00:00:00`, end `2026-10-26T00:00:00` → duration 25 h.
  - `test_end_is_capped_at_now`.
  - `test_inverted_or_unparseable_falls_back_to_hours_back`: start ≥ end, or garbage → `(now - hours_back, now)`, default 24.
  - `test_hours_back_only_is_today_behaviour`.
  - `test_window_is_outside_data`: the `query_history` result has `window` at the top level, and every key of `data` is an entity id.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement** `_history_window`. Parse with `datetime.fromisoformat` after normalising a trailing `Z` to `+00:00`. Naive values → `replace(tzinfo=tz)`. Use `dt_util.get_time_zone(hass.config.time_zone)` in `query_history`.
- [ ] **Step 4:** Run the tests and confirm they pass.
- [ ] **Step 5:** Commit: `fix(history): query the requested window in the house time zone`.

### Task 3: Integration context for chat, voice and `call_service`

**Files:**
- Modify:
  - `__init__.py`: `HGAChatView.post` (≈639-645) and `HGAToolCallbackView.post` dispatch (≈423-445);
  - `core/voice_session.py` (≈150-156);
  - `core/ha_primitives.py` (`call_service`).
- Test: `tests/test_attribution_context.py`.

**Interfaces:**
- Produces:
  - `call_service(hass, tool_args, ha_token: str = "", context: Context | None = None)`;
  - module-level `_conversation_context(runtime_data, conversation_id: str) -> Context | None` in `__init__.py` (the registered `llm_api.llm_context.context`, or `None`);
  - module-level `_CONTEXT_PRIMITIVES: frozenset[str] = frozenset({"_call_service"})`. The dispatcher passes `context=` only to these.

- [ ] **Step 1: Write failing tests.** Load views with `ha_stubs.load_root_package()`. Give the stub `HomeAssistantView` a `context(self, request)` returning a sentinel via monkeypatch.
  - `test_call_service_forwards_context`: the fake `hass.services.async_call` receives `context=ctx`.
  - `test_dispatch_passes_registered_context_to_call_service`.
  - `test_unregistered_conversation_gets_no_context`: dispatch → `call_service(..., context=None)`, and the call still happens.
  - `test_other_primitives_get_no_context_kwarg`: `_get_states` is called with three positional args, as today.
  - `test_chat_view_uses_authenticated_context`:
    - patch `llm.async_get_api` to capture the `LLMContext` argument;
    - stub the add-on client to return a fixed reply;
    - assert the captured `.context` is the sentinel from `self.context(request)`.
  - `test_voice_view_uses_authenticated_context`: same assertion for `HGAVoiceSessionView`. Stub `livekit.api` in `sys.modules`, and load `core/voice_session.py` with `importlib`.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** Replace both `request.get("hass_context")` with `self.context(request)`. Leave the commented native pre-pass alone. Add `_conversation_context`, `_CONTEXT_PRIMITIVES` and the `context` parameter.
- [ ] **Step 4:** Run the tests and confirm they pass. Then run the whole `tests/` folder: no new failures compared with Task 2's run.
- [ ] **Step 5:** Commit: `fix(attribution): chat, voice and service calls carry the HA user`.

### Task 4: Integration `_process_intent` primitive, docs and version

**Files:**
- Modify:
  - `core/ha_primitives.py`: new `process_intent`;
  - `__init__.py`: add `"_process_intent": process_intent` to `PRIMITIVES` and to `_CONTEXT_PRIMITIVES`;
  - `manifest.json`: version `1.3.2`;
  - `CLAUDE.md`: add `_process_intent` to the primitives list and the tool-callback routing block; note the chat/voice context and history exposure/window.
- Test: `tests/test_process_intent.py`.

**Interfaces:**
- Produces: `process_intent(hass, tool_args: {"text": str, "language": str | None}, ha_token: str = "", context: Context | None = None) -> dict`.
  - Success: `{"success": True, "data": ConversationResult.as_dict()}`, the same body `/api/conversation/process` returns.
  - Missing text: `{"success": False, "error": "text is required"}`.
  - On exception: `{"success": False, "error": str(e)}`.
  - Never returns either old-integration marker.
- Consumes: Task 3's `_CONTEXT_PRIMITIVES` and `_conversation_context`.

- [ ] **Step 1: Write failing tests.**
  - `test_runs_builtin_agent_with_context`: patched `conversation.async_converse` is awaited with `agent_id=HOME_ASSISTANT_AGENT`, `conversation_id=None`, `context=ctx`, and the given language. The result is `as_dict()`.
  - `test_language_defaults_to_hass_config`.
  - `test_no_context_uses_empty_context`: `context=None` → `async_converse` gets a `Context` with `user_id is None`.
  - `test_error_never_looks_like_old_integration`: `async_converse` raises → `success False`, and neither marker substring is in the error.
  - `test_dispatch_routes_process_intent_with_context`: through `HGAToolCallbackView.post`, a registered conversation's context reaches `process_intent`.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** Do **not** call `native_intent.try_native_intent`: its intent allow-list would change Jev's behaviour.
- [ ] **Step 4:** Run the whole `tests/` folder. Expected: all new tests pass, with no new failures.
- [ ] **Step 5:** Commit: `feat(intent): _process_intent runs HA's agent as the conversation user`.

### Task 5: Add-on `get_entity_history`: exposed names, local window, local times

Worktree: `ESTAGIO/nexx-conversation-phase0`.

**Files:**
- Modify:
  - `core/ha_tools.py` (`get_entity_history`, ≈873-1075);
  - `core/tools.py` (the `get_entity_history` schema, ≈1059-1090).
- Test: `tests/core/test_entity_history_phase0.py`.

**Interfaces:**
- Consumes (from the integration, Tasks 1–2):
  - `_get_states` with `{"entity_ids": [], "exposed_only": True}`;
  - `_query_history` with `{"entity_ids", "hours_back", "start_time", "end_time"}`;
  - a top-level `window` with `time_zone`.
- Produces:
  - `_house_zone(window: dict | None) -> ZoneInfo | None`, in this order: `window["time_zone"]`, then env `TZ`, then `None`;
  - `_to_house_time(value: str, zone: ZoneInfo | None) -> str` (ISO 8601 with offset; unchanged when the zone is `None` or the value is unparseable);
  - the tool result gains `"window"` when the integration sent one.

- [ ] **Step 1: Write failing tests** with a fake `ha_callback` that records calls.
  - `test_resolution_asks_for_exposed_only`: the first callback is `_get_states` with `exposed_only: True`.
  - `test_model_times_are_sent_unchanged`: `local_start_time="2026-11-15T00:00:00"` arrives as `start_time` exactly, and `hours_back` is still present and computed as today.
  - `test_change_times_shown_in_house_zone`: integration window `time_zone="Europe/Lisbon"` and a change at `2026-07-14T12:00:00+00:00` → shown as `2026-07-14T13:00:00+01:00`.
  - `test_old_integration_without_window_uses_tz_env`: monkeypatch env `TZ=Europe/Lisbon`.
  - `test_no_zone_leaves_utc`: no window and no `TZ` → value unchanged.
  - `test_window_passed_to_model`.
  - `test_schema_examples_have_no_offset`: the `local_start_time`/`local_end_time` descriptions contain "local time" and no `-0700`/`%z`.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** Read `window` from the raw callback response before `normalize_callback_response`. New descriptions:
  - "Start of the period in the house's local time, ISO format without offset, e.g. '2025-01-20T00:00:00'."
  - "End of the period in the house's local time, ISO format without offset, e.g. '2025-01-21T00:00:00'."
- [ ] **Step 4:** Run the new tests plus `tests/core/test_ha_tools.py`. Expected: all pass.
- [ ] **Step 5:** Commit: `fix(history): exposed names, the model's local window and local change times`.

### Task 6: Add-on prompt text: time zone in the preamble, capabilities line removed

**Files:**
- Modify:
  - `core/prompts.py` (`build_user_preamble`, line ≈193);
  - `core/tools.py` (`_CAPABILITIES_LIST`, ≈1355-1365).
  - Add `tzdata` to the add-on requirements only if `ZoneInfo("Europe/Lisbon")` fails in the add-on's Docker base image. Check with `docker run --rm <base image from the Dockerfile> python -c "import zoneinfo; zoneinfo.ZoneInfo('Europe/Lisbon')"`, and record the result in the commit message.
- Test: `tests/core/test_prompts.py` (extend), `tests/core/test_capabilities_text.py` (new).

**Interfaces:**
- Produces: the preamble format with a valid `TZ`, exact:
  - `[Context: it is currently {HH:MM:SS} on {Weekday Month DD, YYYY} (time zone {TZ}).]\n\n`, with "now" taken in that zone;
  - without a valid `TZ`, today's exact string.

- [ ] **Step 1: Write failing tests.**
  - `test_preamble_names_the_zone`: env `TZ=Europe/Lisbon` and a frozen now `2026-07-14T12:00:00Z` → contains `13:00:00 on Tuesday July 14, 2026 (time zone Europe/Lisbon)`.
  - `test_preamble_without_tz_is_unchanged`.
  - `test_invalid_tz_falls_back`: `TZ=Not/AZone`.
  - `test_capabilities_no_longer_promise_usage_patterns`: the regular and showroom capability texts do not contain "usage patterns", and still contain the history line.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** Read `os.environ.get("TZ")` with `zoneinfo.ZoneInfo`, and catch `ZoneInfoNotFoundError` and `ValueError`. Delete exactly the line "Propose specific behaviors and automations based on detected usage patterns, available devices and user preferences."
- [ ] **Step 4:** Run the tests, then `../nexx-conversation/.venv/bin/python scripts/verify_prompt_cache_stability.py`. Expected: tests pass and the script reports stable.
- [ ] **Step 5:** Commit: `fix(prompt): house time zone in the preamble; drop the usage-pattern promise`.

### Task 7: Add-on Jev through `_process_intent`, docs and version

**Files:**
- Modify:
  - `core/intent_router.py` (`try_ha_intent` ≈141, `route_to_ha` ≈188);
  - `api/server.py` (≈184-215: build `ha_callback` before the Jev call and pass it, reusing the same closure as ≈255-262);
  - `livekit_agent/worker.py` (`_make_native_intent_callback` ≈60: pass a callback over `_session_manager.execute_tool(session.conversation_id, ...)`);
  - `config.yaml`: version `2.4.8`;
  - `CLAUDE.md`: Jev flow now goes through the integration primitive, with the fallback rule.
- Test: `tests/core/test_intent_router.py` (extend), `tests/livekit_agent/test_worker_router.py` (extend).

**Interfaces:**
- Consumes: Task 4's `_process_intent` (`{"success": True, "data": <conversation/process body>}`). Through `execute_tool`, a 500 comes back as `{"error": "HTTP 500: … - <integration error>"}`.
- Produces:
  - `route_to_ha(text, ha_token, language=None, assistant_message="", transport=None, ha_callback: Callable[[str, dict], Awaitable[Any]] | None = None) -> str | None`;
  - `_speech_from_body(body: dict, language: str | None) -> str | None`, shared by both paths (today's `action_done` rule and the "Feito."/"Done." default);
  - `OLD_INTEGRATION_MARKERS = ("Tool execution failed", "Failed to create LLM context")`.

- [ ] **Step 1: Write failing tests.**
  - `test_command_goes_through_integration_when_callback_given`: the callback is called once with `("_process_intent", {"text": …, "language": …})` and the HA transport is never hit.
  - `test_old_integration_falls_back_to_supervisor_path`: the callback returns `{"error": "HTTP 500: Internal Server Error - Tool execution failed: Tool \"_process_intent\" not found"}` → exactly one HA HTTP request, and its speech is returned.
  - `test_failed_to_create_llm_context_falls_back`.
  - `test_primitive_failed_is_a_miss`: the error contains `Primitive failed` → returns `None`, and the HA transport is never hit.
  - `test_timeout_is_a_miss_not_a_fallback`: the callback sleeps past the cap → `None`, no HA request.
  - `test_non_action_done_is_a_miss`.
  - `test_no_callback_keeps_today_path`.
  - In `test_worker_router.py`, `test_voice_jev_uses_session_conversation`.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** The integration call runs under the same total time cap as today's HA call. Fall back only when the callback's error string contains one of `OLD_INTEGRATION_MARKERS`.
- [ ] **Step 4:** Run the add-on's full suite: `../nexx-conversation/.venv/bin/python -m pytest -q tests`. Expected: no new failures compared with `origin/staging`. Record both counts in the commit message.
- [ ] **Step 5:** Commit: `fix(jev): run HA intents as the conversation user via the integration`.

### Task 8: History evals in the add-on sandbox

**Files:**
- Create:
  - `sandbox/evals/history_cases.yaml`: the ticket's questions in PT and EN, at least 8;
  - `sandbox/jev_history_check.py`: runs `core.intent_router.is_command` on every case utterance;
  - `tests/sandbox/test_expect_local_day.py`.
- Modify: `sandbox/eval.py`, `evaluate_case` (≈60-87).

**Interfaces:**
- Produces: the case key `expect_local_day: <int>`. It passes when a `get_entity_history` call has a `local_start_time` whose date is today + N (house-local, from env `TZ`) at 00:00:00, and a `local_end_time` that is the next day 00:00:00 or the same day 23:59:59.

- [ ] **Step 1: Write failing tests** for `expect_local_day`, with fixed "today":
  - pass for yesterday 00:00–24:00;
  - pass for 00:00–23:59:59;
  - fail for the last-24-h shape;
  - fail when no `get_entity_history` call is made.
- [ ] **Step 2:** Run the tests, implement, run them again, and confirm they pass.
- [ ] **Step 3: Write the cases.** At least:
  - "as luzes da sala acenderam ontem?" (`expect_local_day: -1`);
  - "houve movimento ontem no quintal?" (`-1`);
  - "quando liguei o esquentador pela última vez?" (`expect_tool: get_entity_history`);
  - "o que aconteceu ontem?" (`-1`);
  - EN versions of the same.

  Device names must exist in `sandbox/fixtures/house.sample.json`. Use the closest existing device and note the substitution in a comment.
- [ ] **Step 4: Run live.**
  - `../nexx-conversation/.venv/bin/python sandbox/eval.py sandbox/evals/history_cases.yaml --model gpt-4o-mini` with `TZ=Europe/Lisbon`;
  - `../nexx-conversation/.venv/bin/python sandbox/jev_history_check.py sandbox/evals/history_cases.yaml`.

  This needs the LLM key and `JEV_API_KEY` from the existing local config. If either is missing, stop and ask the user. Expected: Jev classifies **0** history questions as commands. Record the eval score, even if it is not 100%.
- [ ] **Step 5:** Commit the cases, the runner and the scores in the message: `test(sandbox): history questions — window and Jev must not run them`.

### Task 9: nexx-api `nexx_scene_triggered`

Worktree: `ESTAGIO/nexx-api-phase0`.

**Files:**
- Modify:
  - `src/routes/scene-trigger.ts`: new `buildSceneTriggeredEvent`;
  - `src/routes/scenes.ts`: `POST /api/scenes/:id/trigger` (≈316-353).
- Test: `src/routes/scenes.trigger.test.ts` (extend), `src/routes/scenes.trigger-route.test.ts` (new, Fastify `inject` with `vi.mock`, following `src/routes/backgrounds.test.ts`).

**Interfaces:**
- Produces: `buildSceneTriggeredEvent(scene: { id: string; name: string; statuses: Array<{ entityId: string }> }, userId: string): { scene_id: string; scene_name: string; user_id: string; entity_ids: string[] }`.

- [ ] **Step 1: Write failing tests.**
  - `buildSceneTriggeredEvent maps id, name, user and every status entity in order`.
  - Route: `fires event before the first service call and survives a failing fireEvent`:
    - mock `db.query.scenes.findFirst` to return an enabled scene with two statuses;
    - mock `haClient.fireEvent` to record call order (first run resolves, second run rejects);
    - mock `haClient.callService` to record call order;
    - assert `fireEvent('nexx_scene_triggered', …)` is recorded before any `callService`, and the response body equals today's `{ triggered, sceneId, sceneName, results }` in both runs.
  - Route: `disabled or missing scene fires no event`.
- [ ] **Step 2:** Run the tests and confirm they fail.
- [ ] **Step 3: Implement.** After the enabled check: `try { await haClient.fireEvent('nexx_scene_triggered', buildSceneTriggeredEvent(scene, userId)); } catch (e) { console.error(...) }`. Everything after it is unchanged.
- [ ] **Step 4:** Run `npx vitest run` and `npm run typecheck`. Expected: both pass.
- [ ] **Step 5:** Commit: `feat(scenes): fire nexx_scene_triggered before a scene runs`.

### Task 10: Showroom measurement script (read-only)

**Files** (outside the repos, no git):
- Create: `ESTAGIO/live-tools/medir_eventos.py`, `ESTAGIO/live-tools/test_medir_eventos.py`.

**Interfaces:**
- Produces:
  - CLI: `python medir_eventos.py --url https://<house> --token-file <path> --days 10 --out ESTAGIO/reports/medicao-eventos-<house>-<YYYY-MM-DD>`, which writes `.md` and `.json`;
  - pure `aggregate(history: dict, logbook: list, labels: dict) -> dict`.

  The script uses only the standard library (`urllib`, `json`, `zoneinfo`), and only these GET or read-only calls:
  - `POST /api/template` with `{{ label_entities('nexxteq_expose') | tojson }}`, and the same for `nexxteq_entity` (a read-only render; needs admin);
  - `GET /api/history/period/<start>?filter_entity_id=<exposed>&end_time=<end>&minimal_response&no_attributes`;
  - `GET /api/logbook/<start>?end_time=<end>`.

- [ ] **Step 1: Write failing tests** for `aggregate`, with a synthetic fixture:
  - state changes per entity, per domain and per local day;
  - motion bursts: consecutive `on`s of a `binary_sensor` whose `device_class` is motion, or whose id contains `motion`/`movimento`, less than 120 s apart, counted as one burst; report burst count and the size distribution;
  - per-domain share of logbook rows with `context_user_id`, `context_event_type` and `context_domain`, plus the share whose `context_user_id` is the Supervisor user (passed in);
  - the overlap of the two labels: only-expose, only-entity, both.
- [ ] **Step 2:** Run the tests, implement `aggregate` and the CLI, run again, and confirm they pass. The token is read from the file and sent only in the `Authorization` header. Assert in a test that the report never contains the token string.
- [ ] **Step 3: Ask the user** for an admin showroom token saved in a 600 file, through a `!` command they run. If the showroom is down, stop and report.
- [ ] **Step 4:** Run against the showroom. Check that only the three endpoints above were called. Report the headline numbers to the user.

### Task 11: Local before/after attribution table

**Files:**
- Create: `ESTAGIO/live-tools/verificar_autoria.py`. It reads `/api/logbook/<start>?entity=<id>` on the local HA and prints, for each state change in a window: `entity_id`, `when`, `context_user_id` mapped to a user name, `context_event_type` and `context_domain`.

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Local stack** (`nexx-local-docker-setup` memory): HA `nexx-ha-local`, the supervisor proxy, `nexx-api-local`, and the add-on run from a worktree on the host on port 5001.
  - Create a second non-admin HA user, `teste-fase0`.
  - Two toggleable test entities. Use existing local `input_boolean`s if present, otherwise create them; record what you created so it can be removed.
- [ ] **Step 2: Before.** Run the staging code (integration copied from `origin/staging`, add-on from `origin/staging`, nexx-api `origin/staging`). As `teste-fase0`, do one of each:
  1. app-style REST `light.turn_on`/`input_boolean.toggle`;
  2. chat via LLM;
  3. chat via Jev;
  4. a timer "now";
  5. a scene trigger through nexx-api.

  Also record one change with no user. Save the table.
- [ ] **Step 3: After.** Install the phase 0 integration into the HA volume and restart HA. Run the add-on and nexx-api from the phase 0 worktrees, repeat the same actions and save the table.
- [ ] **Step 4: Acceptance.**
  - Rows 2–5 show `teste-fase0` in "after".
  - Row 5 also has a `nexx_scene_triggered` event just before it, with matching `user_id` and `entity_ids`.
  - Row 1 is unchanged.
  - Show both tables to the user.
- [ ] **Step 5:** Remove the test entities and user if they were created, and restore the local HA's integration to what it was before.

---

## Self-review notes

- **Spec coverage:**
  - §1 → Tasks 1, 5;
  - §2 → Tasks 2, 5, 6;
  - §3 → Task 6;
  - §4 chat/voice/`call_service` → Task 3;
  - §4 Jev → Tasks 4, 7;
  - §4 scenes → Task 9;
  - §5 showroom → Task 10;
  - §5 local → Task 11;
  - Testing: history evals → Task 8;
  - Rollout versions → Tasks 4, 7.
- **Voice** is unit-tested only (Task 3 view context, Task 7 worker), as the spec says.
- **Names used across tasks:** `exposed_only`, `start_time`/`end_time`, `window.time_zone`, `_process_intent`, `_CONTEXT_PRIMITIVES`, `OLD_INTEGRATION_MARKERS` and `nexx_scene_triggered`.
