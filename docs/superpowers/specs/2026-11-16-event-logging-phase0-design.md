# Event logging, phase 0: history fixes, action attribution and measurement — design

Date: 2026-11-16. Ticket: "event logging" (ticket 1 of 3; the others are "Implement pattern recognition" and "House Memory").
Research: `ESTAGIO/reports/Registo de eventos para a IA.md`, `ESTAGIO/reports/Reconhecimento de padrões de uso.md`, `ESTAGIO/research_notes/House Memory/tickets_and_open_questions.md`.
Repos touched: nexx-integration (this repo), nexx-conversation (add-on), nexx-api. All read at `origin/staging` (integration `59a053e`, add-on `1dc56cc`, api `c8213a2`).

## Why

The event archive (phase 1) will record whatever HA records. Before it starts collecting, three things have to be true.

1. **The AI's only history tool must not leak.**
   - `get_entity_history` (add-on `core/ha_tools.py:873-1075`) resolves names against `_get_states` with no filter: every HA entity, including partial-name matches. It then reads their history through `_query_history` (integration `core/ha_primitives.py:381-438`), which has no exposure check either.
   - The AI can therefore read the history of devices the installer never exposed with `nexxteq_expose`.
   - This leak is in the merged product today.
2. **"Yesterday" must mean yesterday.**
   - The add-on turns the model's `local_start_time`/`local_end_time` into a duration (`hours_back`). It treats naive times as UTC.
   - The integration always queries `now - hours_back … now`, so "yesterday" returns the last 24 h.
   - The time preamble (add-on `core/prompts.py:203-207`) gives the local time with no time zone.
3. **Every action path must record who did it.**
   - Today:
     - App taps carry the user.
     - Chat and voice actions carry nobody: both views pass `request.get("hass_context")`, which HA never sets.
     - The "now" part of a timer carries nobody: `call_service` passes no context.
     - Jev-routed commands carry the Supervisor user: the add-on calls HA through the Supervisor proxy with `SUPERVISOR_TOKEN`.
     - Nexx scenes arrive as N separate user calls with nothing tying them together.
   - The ticket's "how many times did *I* turn on the water heater" needs the user. Ticket 2's detector needs person vs system.
   - This cannot be fixed after the fact: data collected with the wrong context stays wrong.

Phase 0 also replaces estimates with numbers. The reports' 150–1150 events/day, the motion-burst reduction and the context fields per path come from code reading and synthetic data, not from a real house.

The assistant's capabilities text (add-on `core/tools.py:1361`) also promises "automations based on detected usage patterns", which nothing implements. It is removed here.

## Goals

- `get_entity_history` reads only entities exposed to the assistant, and answers for the real requested window, in the house's time zone.
- Chat (text and voice), timers, Jev-routed commands and Nexx scenes produce HA events from which phase 1 can tell **which person** acted.
- A read-only measurement of the showroom (volume, bursts, context fields, label overlap).
- A before/after check on the local HA showing the context each action path produces.
- No regression in any mix of old/new add-on and integration.

## Non-goals

- The archive, new AI tools, summaries (phases 1–3).
- Marking chat actions as "via the assistant" (a parent context or an extra event per turn). With this phase, a chat action looks like an app tap by the same person. Ticket 1 doesn't need the distinction. Ticket 2 can treat both as deliberate human actions. Adding it later only loses the distinction for data collected meanwhile.
- Fixing name twins and partial-match picks in `get_entity_history` (phase 2 replaces the tool).
- Unifying `nexxteq_expose` and `nexxteq_entity` (phase 0 only measures the overlap; the coordinator decides).
- Any write to the showroom.

## Anti-goals (failure even if it "works")

- A chat, scene, timer or Jev command that worked before stops working for a normal user.
- A command executes twice because a fallback retried something that had already run.
- An error message or tool result reveals the name or id of a non-exposed entity.
- A new add-on with an old integration (or the reverse) answers worse than today.

## Constraints found in the code

- **Add-on and integration ship separately**, so every change must work against the old version of the other side.
- **HA only lets admins fire events over REST** (`APIEventView.post` is `@require_admin`). WebSocket `call_service` takes no `context`. A scene therefore cannot give its N calls one shared context through either API.
- **With a user in the context, HA checks that user's entity permissions** (`helpers/service.py:934-939`; `entity_service_call` raises `Unauthorized` for non-admin users without `POLICY_CONTROL`). Normal users have full control, so nothing changes for them. A read-only user's chat commands will now be refused, as their app taps already are. This is intended.
- **The user's HA access token is a poor carrier of identity for voice.** The add-on gets it on every text request (`core/addon_client.py:103`), but voice fetches it only once, through `/api/hga/voice/session/{id}/credentials`. The app refreshes its token only within 5 minutes of expiry (`oauth2_tokens.dart`), so a voice session starts with 5–30 minutes of validity left.
- **A 401 on HA Core is not free.** Each one logs a warning and creates a "Login attempt failed" notification for admins (`http/ban.py`). With `login_attempts_threshold` set, it counts towards banning the caller's IP, written to `ip_bans.yaml` until removed by hand.
- **The integration already keeps the user for the whole conversation.** The `llm_api` registered per `conversation_id` (`core/runtime.py`) carries the LLM context for both text and voice sessions.
- **Open PRs touch the same files:** integration #19/#20 (`__init__.py`), add-on #25/#27/#28 (prompts, tools). Phase 0 branches from `origin/staging`. Merges are settled when those PRs land, in whatever order they land.
- **The Jev router is on by default** (`NATIVE_INTENT_ENABLED: true`), so its attribution matters in every house that has a Jev key.

## Approaches

**Jev attribution** (the user chose to fix it in this phase rather than later):
- *A1 — new integration primitive `_process_intent`* (chosen). It runs HA's built-in agent with the conversation's registered context. One mechanism covers text and voice for the whole session, and no user token is involved.
  - Old integrations don't have the primitive. For them, the add-on falls back to today's path, and the rule that decides when to fall back is exact (§4).
  - Cost: work in two repos.
- *A2 — call HA Core directly (`http://homeassistant:8123`) with the user's token*, as nexx-api does. Add-on only.
  - Rejected after the builder check: on voice the token often expires minutes into the session.
  - After that, every Jev command would hit a 401, with an admin notification each time and a possible IP ban of the add-on.
  - Skipping the call once the token's `exp` has passed avoids the 401s, but voice attribution would still stop after a few minutes.
- *B — leave Jev for later.* Rejected by the user.

**Scene grouping:**
- *S1 — fire `nexx_scene_triggered` from nexx-api before executing* (chosen). It is fired with `SUPERVISOR_TOKEN` (non-admin users can't fire events), with `user_id` and the target `entity_ids` in the data. Phase 1 links the following service calls by user + entity + a short window. Scene execution is unchanged.
- *S2 — run the scene as one HA script call* so all actions share one context. Rejected: it changes how every scene executes, for a logging benefit.
- *S3 — give the N calls a parent context.* Impossible through REST or WebSocket (see constraints).

**Exposure check:**
- *E1 — filter by HA's assistant exposure* (`async_should_expose(hass, "conversation", entity_id)`) (chosen). `label_exposure.py` keeps it equal to the `nexxteq_expose` label. It is the same gate HA applies to the native tools, and it behaves sensibly if the label does not exist.
- *E2 — filter by the label directly* (`resolve_labeled_entities`). This duplicates the gate, and the label-missing case (`None`) needs its own rule.

## Design

### 1. History: exposure (integration + add-on)

- **Integration `query_history`:** if any requested `entity_id` is not exposed (`async_should_expose(hass, "conversation", entity_id)` is false), it rejects the whole request with a generic error that names no entity: `{"success": false, "error": "history not available for one or more requested entities"}`.
  - A `KeyError` (exposure store not ready) counts as not exposed, as in `label_exposure.py`.
  - Why reject rather than drop: the old add-on builds an entry for every name it resolved. If the id were silently dropped, the model would still see the hidden entity's id with "0 changes" and would answer "no activity", which is false.
  - With the error, the old add-on answers "Failed to query entity history" and names nothing.
  - The new add-on never sends a non-exposed id (next point), so it never hits this error except in a race with a label change.
- **Integration `get_states`:** accepts an optional `exposed_only: true`. When set, it returns only exposed entities. Without it, behaviour is unchanged, because scene resolution (`core/tools.py:641`) and timers also call it and need today's behaviour.
- **Add-on `get_entity_history`:** calls `_get_states` with `exposed_only: true`, so names resolve only among exposed entities. Against an old integration the flag is ignored, and the leak remains until the integration is updated. The integration is the authority.

### 2. History: window and time zone (integration + add-on)

- **Integration `query_history`:** accepts optional `start_time` and `end_time` (ISO 8601).
  - Naive values are local times in `hass.config.time_zone`. Aware values are converted.
  - If both parse and `start < end`, the query uses them, with `end` capped at now.
  - Otherwise it falls back to `hours_back` exactly as today, so old add-ons are unaffected.
  - The effective window (`start`, `end`, in the house time zone) is returned as a top-level `window` key next to `success`, **not** inside `data`. The old add-on reads every key of a dict `data` as an entity id (`core/ha_tools.py`, `isinstance(history_data, dict)`), so `data` keeps exactly today's shape.
- **Add-on `get_entity_history`:**
  - Sends `start_time`/`end_time` exactly as the model gave them (no forced UTC), plus `hours_back` computed as today, so an old integration behaves as today.
  - Returns the effective window to the model when the integration provides it.
  - Formats every change `time` in the house time zone, as ISO 8601 with offset, so the model never converts from UTC. Today the values are UTC, which is invisible in Lisbon in winter and an hour off in summer.
    - The zone comes from `window.time_zone` when the integration sends it (new integration: `hass.config.time_zone`), otherwise from the `TZ` environment variable, otherwise the value stays UTC as today.
    - The conversion is done in the add-on, because the integration's `data` keeps its shape.
  - The tool description says the times are the house's local time.
- **Add-on time preamble:** states the house time zone and computes "now" in it, e.g. `[Context: it is currently 14:05:00 on Monday November 16, 2026 (time zone Europe/Lisbon).]`.
  - Source: the `TZ` environment variable the Supervisor sets in add-on containers, read with `zoneinfo`. Add `tzdata` if the image has no zone files.
  - Fallback: today's output.
  - The builder verifies `TZ` in a real add-on container before relying on it, and keeps `scripts/verify_prompt_cache_stability.py` passing.

### 3. Capabilities text (add-on)

Remove the line "Propose specific behaviors and automations based on detected usage patterns, available devices and user preferences." from `_CAPABILITIES_LIST`. Both the regular and the showroom intro use it. Nothing else in the text changes.

### 4. Attribution

- **Chat (`HGAChatView`) and voice (`HGAVoiceSessionView`)** build the LLM context with `self.context(request)` instead of `request.get("hass_context")`. HA-native tool calls made through that `llm_api` then carry the user. The commented-out native pre-pass is left as it is.
- **`call_service` primitive.**
  - The tool-callback dispatcher passes the conversation's context to `call_service`: the context of the `llm_api` registered for that `conversation_id`, or none if there isn't one.
  - `call_service` forwards it to `hass.services.async_call(..., context=...)`.
  - Other primitives keep their signature.
  - The timer's "now" action and any other add-on direct service call made during a chat then carry the user.
  - The later reversal stays an HA automation with `parent_id`, as today.
- **Jev (integration + add-on, A1).**
  - **Integration:** a new primitive `_process_intent` with `{text, language}`.
    - It calls `conversation.async_converse(hass, text, None, context, language, agent_id=HOME_ASSISTANT_AGENT)`.
    - `context` is the one registered for the `conversation_id`. With no registration, it uses none, as the on-demand path does today.
    - It returns `{"success": true, "data": result.as_dict()}`, the same body `/api/conversation/process` returns.
    - It does **not** reuse `native_intent.try_native_intent`, whose intent allow-list would change which commands Jev accepts. The add-on keeps its own rule (accept only `action_done`).
  - **Add-on:** `route_to_ha` gets the turn's tool callback, built with the `conversation_id` that the text path (`api/server.py`) and the voice worker already have. It then calls `_process_intent` instead of POSTing to the Supervisor proxy.
    - **Fallback rule.** An old integration doesn't know `_process_intent`, so it routes the call to `llm_api.async_call_tool`. That call fails with "tool not found" before anything runs, and comes back as `{"success": false, "error": "Tool execution failed: …"}` (or "Failed to create LLM context" if it can't build an API).
    - Only those two error prefixes, which come from the integration's own released code, trigger today's path (`HA_URL` + `SUPERVISOR_TOKEN`). The new integration never returns them for `_process_intent`.
    - Any other failure keeps today's meaning: a miss, so the turn goes to the LLM. A command can therefore never run twice.
  - Text and voice share the same function. With the chat/voice context fix above, voice commands carry the user for the whole session.
- **Scenes (nexx-api, S1).**
  - `POST /api/scenes/:id/trigger` awaits `haClient.fireEvent('nexx_scene_triggered', { scene_id, scene_name, user_id, entity_ids })` after the scene is found and enabled, and before the service calls.
  - `fireEvent` already uses `SUPERVISOR_TOKEN`, logs and swallows its own errors, and never blocks the trigger.
  - Execution, order and response are unchanged.
  - The AI's `trigger_scene` goes through the same route, so it gets the event too.
  - No app or integration code listens to the new event type (the app subscribes only to `state_changed` and `entity_registry_updated`).

### 5. Measurement (read-only)

**Showroom.** A script outside the product repos (`ESTAGIO/live-tools/`). It reads the HA URL and a token from a 600 file and never prints the token. It does only reads:
- entity registry over WebSocket (needs an admin token) → the `nexxteq_expose` and `nexxteq_entity` sets and their overlap;
- `history/history_during_period` for the exposed set over the recorder's retention (minimal response, no attributes) → state changes per entity, per domain and per day; motion on→on gaps and burst sizes;
- logbook for the same window → how often each `context_*` field is filled per domain: `context_user_id`, `context_event_type`, `context_domain`, Supervisor user vs real users.

Output: a markdown report in `ESTAGIO/reports/` with the raw counts as JSON beside it.

**Local HA (before/after).** On the local Docker HA with two HA users, run each path once and read the logbook context of the resulting state change:
1. app-style REST call with the user token;
2. chat via LLM;
3. chat via Jev;
4. timer "now";
5. scene trigger via nexx-api;
6. a state change with no user (stand-in for a physical switch).

Run it on staging code first, then on the phase 0 branches. The table of results is the acceptance test for §4.

Voice is not run live: that would need LiveKit and Deepgram on the local stack. It is covered by unit tests on two things:
- the voice view's context;
- `call_service` and `_process_intent` called for a conversation registered the way the voice view registers it.

### Compatibility

| Add-on | Integration | History | Chat/voice/timer attribution | Jev |
|---|---|---|---|---|
| old | old | today | today | today |
| new | old | names still resolve among all entities (leak remains until the integration is updated); window as today (`hours_back`); times shown locally | none (needs new integration) | today (fallback) |
| old | new | a request for a non-exposed entity gets a generic error; exposed entities as today (window `hours_back`, UTC times) | user ✓ | today |
| new | new | ✓ | ✓ | ✓ |

nexx-api's scene event is independent of both.

## Testing

- **Unit tests in each repo:**
  - exposure filter, including the `KeyError` case and an exposed/non-exposed mix;
  - window parsing (naive, aware, inverted, missing, DST boundary in Europe/Lisbon);
  - the old-shape response still parsed by the add-on;
  - context passed to `async_call`;
  - `_process_intent` with and without a registered context;
  - the add-on's fallback rule, including no fallback and no retry on any other error;
  - capabilities text;
  - local formatting of change times (including the DST boundary);
  - the scene event fired before the calls, with a failure in `fireEvent` not failing the trigger.
- **Local before/after table** (§5).
- **History evals in the add-on sandbox** (new, small; needs an LLM key and a Jev key, both used before). The sandbox has a single history case today. Add the ticket's history questions, in PT and EN: "as luzes X acenderam ontem?", "houve movimento ontem no quintal?", "quando liguei o esquentador pela última vez?", "o que aconteceu ontem?", and two or three more. Check two things:
  1. **Jev's classifier does not take them for commands.** A question with a command verb, such as "when did I last turn on the water heater", must never run. After this phase, a wrong run would also be recorded as the user's own action.
  2. **With a mocked HA, the model calls `get_entity_history` with the right local window** ("ontem" = yesterday 00:00–24:00 local).

  Existing evals run unchanged.

## Rollout

- One branch `feat/event-logging-phase0` per repo, from `origin/staging`.
- Version bumps: add-on and integration patch versions, settled at merge time against the open PRs' bumps.
- No push and no PR until the user asks.

## Left to the builder

- Exact test layout per repo. Integration tests run as plain Python, not pytest collection, because of the root `__init__.py`.
- Checking `TZ` in a real add-on container, and adding `tzdata` if needed.
- The exact HA error text and where the window keys go (outside `data`, see §2).
- The script's file name and report layout.

## Calls made after the builder check (author's, not the user's)

- Jev moved from A2 (direct call with the user token) to A1 (integration primitive), for the voice token and 401 reasons above.
- A request for a non-exposed entity gets a generic error instead of being silently dropped.
- Change times are shown in the house's local time.
- History evals were added, including a check that Jev does not run history questions.
- Voice is not tested live, only with unit tests.

## Open, needs the user

- **A token for the showroom:** admin, read-only use, stored in a 600 file that is never printed. It is needed only for the showroom measurement. The showroom was also down on 2026-11-09/11.
