# CLAUDE.md — nexxteq-integration

## System Overview

Nexxteq is a smart home system built on Home Assistant, spanning 4 repositories:

- **nexxteq-api** — Node.js/Fastify REST API add-on. Per-user database (SQLite/Drizzle) for scenes, favorites, rooms, devices, FCM tokens. Port 3000.
- **nexxteq-mobile** — Flutter mobile app. Riverpod state, GoRouter navigation, OAuth2 auth. Controls devices, manages scenes, AI chat/voice.
- **nexxteq-addon** — Python/FastAPI add-on. Nexx Integration (HGA) — AI conversation engine (imperative loop, no LangGraph). Text (HTTP) and voice (LiveKit). Port 5001.
- **nexxteq-integration** — HA custom integration (`nexx_integration`). Bridges HA APIs with HGA add-on. Tool routing, automation management, voice session JWT. Distributed via HACS from the public repo (`custom_components/nexx_integration/`).

All components run on/connect to a Home Assistant OS instance. The mobile app communicates with HA Core (OAuth2, WebSocket, REST), the Nexx API (CRUD), and the Integration (chat/voice). The Integration forwards AI requests to the Add-on, which calls back for tool execution.

## This Component

HA custom integration (domain: `nexx_integration`). Bridges Home Assistant's native APIs with the HGA add-on. Responsibilities:

- **HA primitive operations**: Exposes low-level HA operations (service calls, state reads/writes, file I/O, recorder queries, camera images) as primitives callable by the add-on
- **Tool routing**: Receives tool callback requests from the add-on, dispatches to primitives or HA's LLM API for native tools
- **Voice session JWT**: Generates LiveKit access tokens with HMAC-SHA256 instance signatures for security isolation
- **Notification sensors**: Publishes `sensor.nexx_automations_updated` and `sensor.nexx_scenes_updated` for Flutter app state sync
- **Timers** (card #77, `docs/contracts/timer-contract.md`): owns timed actions. One HA `timer` entity `timer.hga_<8 hex>` per timer (restore on), record in `.storage/nexx_integration.timers`, runs the device action itself on `timer.finished`. Legacy: cleans old `[HGA Timer…` pool automations
- **Intentionally thin**: Most business logic (automation orchestration, entity history formatting) lives in the add-on. Timers are the exception: the integration owns them

---

## Architecture

Flat structure under `custom_components/nexx_integration/` (deployed) or repo root (development):

```
nexxteq-integration/
├── __init__.py              # Main module. Setup, HTTP views, primitive dispatcher, cleanup
├── config_flow.py           # Config + Options flow. Validates add-on URL, LiveKit settings
├── conversation.py          # Conversation entity. Deprecated for the mobile app (use /api/hga/chat); still a selectable HA Assist agent
├── const.py                 # Constants: DOMAIN, config keys, defaults, signals
├── native_intent.py         # Native intent resolution via HA's built-in conversation agent
├── floor_context.py         # Floor/area context injection for the Assist api_prompt
├── prompt_compact.py        # One-line-per-device list, drops HA's timer disclaimer + GetDateTime/HassCancelAllTimers (add-on >= 2.8.7 parses it)
├── floor_plan.py            # Pure floor-map rendering (no HA imports)
├── label_exposure.py        # Mirrors HA "conversation" exposure to the EXPOSE_LABEL label
├── broadcast.py             # Broadcast label (created at start-up), `_broadcast_targets` primitive, api_prompt line (card #87)
├── broadcast_plan.py        # Pure broadcast-target planning (no HA imports)
├── panel.py                 # Nexx Panel WebSocket commands (register/subscribe/ack/unregister) + PanelHub store (card #87)
├── media_player.py          # One media_player per registered Nexx Panel; play_media -> announce event to the panel
├── notify_action.py         # registers nexx_integration.send_notification
├── exposure_plan.py         # Pure exposure-reconcile planning (no HA imports)
├── tool_schema.py           # Schema -> OpenAPI conversion + JSON-safety guard for /api/hga/tools
├── manifest.json            # Integration metadata. Requirements: aiofiles, voluptuous-openapi, livekit-api (aiohttp/pyyaml are HA-bundled)
├── translations/
│   └── en.json              # UI strings for config/options flow
├── tests/                   # Pure-Python tests (identity, exposure/floor plan, tool schema, config flow)
└── core/
    ├── __init__.py           # Exports AddonClient, HGAData
    ├── addon_client.py       # HTTP client for add-on API (conversation, health_check, chat_available)
    ├── app_report_view.py    # HGAAppReportView — app error reports → one ERROR log record (Bug Reporter add-on reads it)
    ├── api_proxy.py          # NexxApiProxyView — authenticated streaming reverse-proxy to the Nexx API add-on
    ├── remote_access.py      # RemoteAccessView — /api/nexx_remote_access/* (any user; the add-on decides) → Nexx Remote Access add-on
    ├── identity.py           # resolve_request_user_id(): user_id from the authenticated HA user only
    ├── automation_merge.py   # Pure helpers for automations.yaml: upsert_entry, config_hash, check_merge_integrity, atomic_write_text
    ├── notify.py             # send_notification logic: body, POST /api/notifications/send, system-user token
    ├── ha_primitives.py      # 9 HA primitive operations (call_service, get_states, read/write/upsert automations, etc.)
    ├── runtime.py            # HGAData dataclass. Per-conversation LLM API registry
    ├── voice_session.py      # HGAVoiceSessionView. LiveKit JWT generation with HMAC-SHA256 signatures
    ├── timer_contract.py     # Pure timer contract v1 rules (records, create defaults, attributes, cancel args)
    ├── timer_service.py      # TimerManager: create/list/cancel, finish/cancel/pause listeners, restart recovery (no HA imports)
    ├── timer_store.py        # Store .storage/nexx_integration.timers
    ├── timer_entities.py     # ONLY HA-internal timer code: NexxTimer(Timer) added to hass.data[DATA_TIMER].component
    └── timer_legacy.py       # Pure helpers for old pool timers (timer.hga_1..5 + [HGA Timer… automations)
```

---

## Data Flow

### Chat (Text)
```
Flutter app
  → POST /api/hga/chat (HA auth required)
    → user_id = authenticated HA user (body user_id is ignored)
    → Integration registers LLM API for conversation_id
    → Integration forwards to add-on POST /api/conversation
      → Add-on uses pushed tools from request (or fetches from GET /api/hga/tools)
      → Add-on calls tools via POST /api/hga/tool_callback/{conversation_id}
        → Integration routes: HA primitive OR HA LLM API async_call_tool
      → Add-on returns AI response text
    → Integration unregisters LLM API
  ← JSON { response, conversation_id }
```

### Remote access consent (card #37)
```
Nexx Remote Access add-on → Supervisor discovery (service nexx_integration, kind remote_access,
  {host, port, secret}) → config_flow.async_step_hassio keeps it in hass.data (no config entry)
Flutter app (any HA user) → /api/nexx_remote_access/requests | requests/{id}/accept|deny | revoke
  → integration adds the caller's HA user id (POST body ha_user_id, GET header X-Nexx-HA-User-Id)
  + the shared secret → add-on :8100 /api/...
  The add-on decides (card #91: its `approvers` option; default HA admins) → 403 not_admin otherwise.
  Older add-on (GET answer without `approvers`) + non-admin → 403 not_admin here.
  Add-on missing → 503 remote_access_not_installed.
```
Discovery is accepted only from the add-on slug `nexx_remote_access` / `<repo>_nexx_remote_access`;
once known, another slug never replaces it (the same add-on may update its secret).
Contract: `Nexxteq/nexx-remote-access` CLAUDE.md ("Integration API"). Design: nexx-push-relay
`docs/superpowers/specs/2026-12-18-remote-agent-access-design.md`.

### Voice (LiveKit)
```
Flutter app
  → POST /api/hga/voice/session (HA auth required)
    → Integration registers LLM API for conversation_id
    → Integration stores the caller's HA token server-side (never in the JWT:
      JWTs are signed, not encrypted)
    → Integration generates LiveKit JWT with:
        - thread_id, user_id (authenticated HA user)
        - instance_id + instance_sig (HMAC-SHA256 proof of origin)
    → Integration returns { livekit_url, token, room_name, conversation_id }
  → Client joins LiveKit room with token
  → LiveKit worker (add-on) fetches the HA token from
    GET /api/hga/voice/session/{conversation_id}/credentials (admin/Supervisor only)
  → LiveKit worker uses same tool callback flow as chat
```

### Tool Callback Routing
```
Add-on POST /api/hga/tool_callback/{conversation_id}
  → { tool_name, tool_args }   (caller must pass _is_privileged; the user's
     ha_token is looked up server-side from the session store, never trusted from the body)

HA Primitives (thin operations, no business logic):
  - _call_service            → hass.services.async_call (any HA service)
  - _get_states              → hass.states.get / async_all
  - _read_automations_file   → reads automations.yaml, returns the raw list and each entry's hash
  - _write_and_reload_automations → validates, writes file, reloads
  - _delete_automation_entry → removes automation by ID, reloads
  - _upsert_automation       → creates or replaces one entry under the shared write lock, with optional if_match
  - _set_sensor_state        → hass.states.async_set (notification sensors)
  - _query_history           → recorder significant states query (raw data)
  - _get_camera_image        → camera.async_get_image → base64
  - _notify_scene_change     → updates sensor.nexx_scenes_updated (legacy)
  - _broadcast_targets       → entities labelled `nexxteq-broadcast` (media_player / assist_satellite:
                               entity_id, name, area, domain, state; entity or device label; one per Voice PE)
                               + preferred pipeline tts_engine/language/voice
  - _broadcast_play          → {message, entity_ids}: re-checks the label, announce (satellite) / play_media of a TTS
                               media-source id (media player); 1 s to fail fast, then plays in the background
  - _timer_create / _timer_list / _timer_cancel → TimerManager (timer contract v1)
  - cancel_timed_action (old app, tool_callback/flutter_cancel) → _timer_cancel for timer.hga_<hex>,
    legacy cancel (timer.cancel + delete its [HGA Timer… automation) for timer.hga_1..5

HA-native tools (delegated to LLM API):
  - Any other tool_name → llm_api.async_call_tool(ToolInput)
  - On-demand LLM API creation if none registered (e.g., agents-playground)

Business logic tools (orchestrated in add-on, call primitives above):
  - create_timed_action, list_active_timers, cancel_timed_action (call the _timer_* primitives; older add-ons still write [HGA Timer… automations)
  - add_automation, get_automations, update_automation
  - get_entity_history
```

---

## Cross-Repo Integration

### Add-on (nexxteq-addon)
- `AddonClient` calls add-on HTTP API at configured URL (default `http://eba3886d-nexx-conversation:5001`, the Supervisor-internal hostname)
- Endpoints called: `/api/conversation`, `/api/health`. (The add-on's LLM memory lives in its own `remember`/`forget` tools, not an integration endpoint.)
- The `user_id` sent to `/api/conversation` and put in voice JWT metadata **scopes per-user LLM memories in the add-on**, so it must always be the authenticated HA user (`core/identity.py`). Never take it from the request body.
- `/api/conversation` also gets the user's `language`: `/api/hga/chat` sends only the app's (body `language`, text only, via `core/addon_client.body_language`; HA's configured language is just the LLM-context fallback); `conversation.py` sends `user_input.language`. The add-on's Jev router asks HA's intent engine in that language. Omitted when empty or not text (the add-on then uses `en`, like voice). Tested in `tests/test_addon_language.py`.
- Integration pushes tools with text conversation requests; add-on also pulls from `GET /api/hga/tools` (voice sessions, cache refresh)
- Add-on calls HA primitives via `POST /api/hga/tool_callback/{conversation_id}`

### Mobile App (nexxteq-mobile)
- App calls `GET /api/hga/capabilities` (any logged-in user) to learn if the chat can answer (`chat_available`); it comes from the add-on's `/api/health`, `null` when unknown. Tested in `tests/test_capabilities.py`
- App calls `POST /api/hga/chat` for text conversations (HA Bearer token auth)
- App calls `POST /api/hga/voice/session` for voice sessions (returns LiveKit connection details)
- App subscribes to `sensor.nexx_automations_updated` and `sensor.nexx_scenes_updated` via HA WebSocket for real-time sync

### HA Core
- LLM API: `llm.async_get_api()` for tool schemas and execution
- Automation: reads/writes `automations.yaml`, validates with `_async_validate_config_item`, reloads via `automation.reload` service
- Recorder: `recorder_history.get_significant_states_with_session` for entity history
- Camera: `camera.async_get_image` for snapshots
- Config entries: stores addon_url, LiveKit settings, instance_id, instance_secret
- Conversation platform: `HGAConversationEntity` — deprecated for the mobile app's chat path (use `/api/hga/chat`), but still registered (`conversation.py` `async_setup_entry`) and selectable as an HA Assist conversation agent (e.g. a Home Assistant Voice device can route through it)

### Nexx API (nexxteq-api)
- **Push notifications**: action `nexx_integration.send_notification` (title, message, critical,
  user_ids, data) → `POST {nexx_api_url}/api/notifications/send` → vendor push relay → Firebase.
  Auth: short-lived access token of a hidden HA **system user** "Nexx Integration" (`system-admin` group,
  created on first use; `core/notify.py::get_access_token`). Nexx API accepts send from admins only.
  Errors raise `HomeAssistantError` (visible in the automation trace). Tested in `tests/test_notify.py`.
- Scene changes from add-on trigger `_set_sensor_state` primitive to update `sensor.nexx_scenes_updated`
- **API proxy** (`core/api_proxy.py::NexxApiProxyView`, `requires_auth = True`): an authenticated streaming reverse-proxy at `/api/nexx_api/{path:.*}`. The mobile app reaches the Nexx API through this single HA URL instead of a `*-api` subdomain — so the API port is never public. It strips hop-by-hop headers, forwards the caller's `Authorization` verbatim, streams both directions, and returns 502 on an upstream error. Upstream base URL from `nexx_api_url` config (default `http://eba3886d-nexx-api:3000`). Registered in `__init__.py` `async_setup_entry` via `hass.http.register_view(NexxApiProxyView(hass, nexx_api_url))`.

---

## Key Patterns

### Per-Conversation LLM API Registry
- `HGAData._llm_apis: dict[str, llm.APIInstance]` maps conversation_id to LLM API
- Registered before forwarding to add-on, unregistered after response
- Allows concurrent conversations with independent tool contexts
- On-demand creation for conversations without pre-registration (e.g., LiveKit agents-playground)

### HMAC-SHA256 Voice Token Security
- Each HA instance generates a unique `instance_id` (UUID) and `instance_secret` (256-bit random)
- Voice tokens include `instance_sig = HMAC-SHA256(secret, instance_id:conversation_id)`
- Add-on worker validates signature to ensure token originated from this HA instance
- Prevents cross-instance token reuse even if instance_id is known

### Push + Pull Tool Architecture
- Integration pushes tool schemas with text conversation requests (eliminates cache-miss latency)
- Integration also serves tools at `GET /api/hga/tools` for voice sessions (worker prewarm/cache) and backward compatibility
- Keeps sensitive data (entity lists, tool schemas) server-side

### Timers (card #77, contract `docs/contracts/timer-contract.md`)
- `core/timer_service.py` `TimerManager`, kept in `hass.data[DOMAIN]["timers"]`. Set-up: load store → listen to `timer.*` events → re-add every stored timer (HA restores it; no saved state → rebuilt from the record; ended while down → finished now). An `after_delay` action more than 30 min late is skipped (`TIMER_MISSED`); a `for_duration` undo always runs.
- Device operations: `homeassistant.turn_on/turn_off/toggle` (covers included).
- Timers that end while HA is starting are queued and run at `async_at_started` (device integrations loaded). Delivery is at-least-once: a finish not yet saved when HA stops runs again at start-up.
- `async_reload_entry` calls unload/setup directly (no `async_on_unload` callbacks), so `_async_setup_timers` stops the previous manager itself. While the entry is unloaded, timers keep counting but nothing acts; the next setup finishes any that ended (state idle, record still stored).
- HA has no public API to create timer helpers from an integration, so `core/timer_entities.py` adds `NexxTimer(Timer)` entities to HA's timer component (`DATA_TIMER`). No unique_id → no registry entries. If HA changes this, `_timer_*` answer `timer_unavailable`. Checked against HA 2026.12.2.
- The app reads the `timer.hga_<hex>` entities (attribute `nexx_timer: 1`) and controls them with HA's `timer.*` services; no new endpoint.
- Legacy (one release): `hga_automation_cleanup` listener, `/api/hga/timer_cleanup`, and a start-up cleanup delete `[HGA Timer…` automations whose pool timer is idle or gone (paused is kept).

### Notification Sensors
- `sensor.nexx_automations_updated` — set on create/update/delete of automations
- `sensor.nexx_scenes_updated` — set on scene changes via add-on
- Flutter app subscribes via HA WebSocket `state_changed` events

---

### Request identity
- `/api/hga/chat` and `/api/hga/voice/session` derive `user_id` from `request["hass_user"]` (`resolve_request_user_id`), falling back to `"default_user"` (the add-on treats that as anonymous: household memories only).
- The deprecated `conversation.py` entity uses `user_input.context.user_id`; its `ha_token` is empty, so add-on tools that need the user's token fail on that path.

### Privileged endpoints
- `_is_privileged(request)` = the request is authenticated as an HA **admin** user. Supervisor proxies add-on calls as its admin service user, so this is the trust boundary for add-on-only endpoints (tool callback, voice credentials, instance secrets in `/api/hga/tools`). It cannot match the add-on's `SUPERVISOR_TOKEN` directly (Supervisor strips it).

---

## API Endpoints

All registered as `HomeAssistantView` subclasses in `__init__.py` setup:

| Endpoint | Method | Auth | Handler Class | Purpose |
|---|---|---|---|---|
| `/api/hga/tools` | GET | Optional | `HGAToolsView` | Returns HA tool schemas + api_prompt. Instance credentials only for privileged (admin) callers. |
| `/api/hga/tool_callback/{conversation_id}` | POST | Privileged | `HGAToolCallbackView` | Receives tool calls from add-on, routes to internal handlers or HA LLM API. |
| `/api/hga/voice/session/{conversation_id}/credentials` | GET | Privileged | `HGAVoiceCredentialsView` | Returns the stored HA token for a voice conversation (add-on worker only). |
| `/api/hga/chat` | POST | Yes | `HGAChatView` | Text chat endpoint for Flutter app. `user_id` = authenticated HA user. Registers LLM API, forwards to add-on, returns response. |
| `/api/hga/capabilities` | GET | Yes (any user, not admin-only) | `HGACapabilitiesView` | `{chat_available: true\|false\|null}` from the add-on's `/api/health` (`AddonClient.chat_available`, 5 s timeout; `null` = no usable answer). Read on every request. App hides the chat when false. |
| `/api/hga/bug_report` | POST | Yes (any user) | `HGAAppReportView` | The app reports a failed call: `{error_type, route, app_version, method?, status?}` (route = template like `/api/nexx_api/rooms/{id}`, version starts with a digit), fixed shapes only (no free text, no query string; else 400). Logged once as ERROR of `custom_components.nexx_integration.app_report` (204), which the Nexx Bug Reporter add-on files as `nexx_app`. Max 30 per 10 min per box (429). `core/app_report_view.py`, `tests/test_app_report.py`. |
| `/api/hga/voice/session` | POST | Yes | `HGAVoiceSessionView` | Creates LiveKit voice session. Returns JWT, room name, LiveKit URL. |
| `/api/hga/automation` | GET | Privileged | `HGAAutomationCollectionView` | All entries of automations.yaml with their hashes, for the Nexx API. |
| `/api/hga/automation` | POST | Privileged | `HGAAutomationCollectionView` | Creates an automation. Generates the id (`uuid4().hex`). Returns `{id, entity_id, hash}`, or `{error, code}`. |
| `/api/hga/automation/{automation_id}` | GET | Yes | `HGAAutomationView` | Returns one raw entry. Any logged-in user: the app reads it with the person's own token. |
| `/api/hga/automation/{automation_id}` | POST | Privileged | `HGAAutomationView` | Replaces an existing automation, with `if_match` (409, code `conflict`, if it changed meanwhile). POST because the Supervisor proxies only GET, POST and DELETE to `/core/api`. |
| `/api/hga/automation/{automation_id}` | DELETE | Privileged | `HGAAutomationView` | Deletes automation by ID from automations.yaml. |
| `/api/hga/timer_cleanup` | POST | Privileged | `HGATimerCleanupView` | Legacy: deletes `[HGA Timer…` automations whose pool timer is idle or missing (paused is kept). Also run once at start-up. |
| `/api/nexx/onboarding/check` | POST | **None** (code + global failure limit) | `OnboardingCheckView` | Customer onboarding (card #55): is this invitation code usable? `{valid, expires_at}` |
| `/api/nexx/onboarding/register` | POST | **None** (code + global failure limit) | `OnboardingRegisterView` | Creates a **non-admin** HA user (+ person) from an invitation. Contract + error codes: `docs/superpowers/plans/2026-12-20-cfGmIWDA-onboarding.md` |
| `/api/nexx/onboarding/recover` | POST | **None** (always 202, global request cap) | `OnboardingRecoverView` | Forgot password: emails a 6-digit code to an onboarded account (in the background, via Nexx API → relay). Never says whether the email exists |
| `/api/nexx/onboarding/reset` | POST | **None** (code + global failure limit) | `OnboardingResetView` | Sets the new password with the code, removes every refresh token of that user. `{username}` |
| `/api/nexx_api/{path:.*}` | GET/POST/PUT/DELETE/PATCH/HEAD/OPTIONS | Yes | `NexxApiProxyView` | Authenticated streaming reverse-proxy to the Nexx API add-on (single HA URL, no `*-api` subdomain). Forwards `Authorization`, strips hop-by-hop headers, 502 on upstream error. |

---

## Important Files

| File | Description |
|---|---|
| `__init__.py` | Main module. HTTP views, primitive dispatcher, timer cleanup event handler, setup/unload. |
| `config_flow.py` | Config flow with add-on URL validation (`/api/health` check). Options flow for reconfiguration. LiveKit settings optional. |
| `conversation.py` | Conversation entity implementing `AbstractConversationAgent`. Deprecated for the mobile app (use `/api/hga/chat`), but still registered and selectable as an HA Assist conversation agent (the source docstring still says deprecated). Same flow as `/api/hga/chat` but via the HA conversation API. |
| `const.py` | Domain (`nexx_integration`), config keys, defaults (`addon_url` = `http://eba3886d-nexx-conversation:5001`, `nexx_api_url` = `http://eba3886d-nexx-api:3000`), signal names, instance isolation keys. |
| `core/addon_client.py` | `AddonClient` — async HTTP client (aiohttp) for add-on. Methods: `conversation`, `health_check`, `chat_available` (plus module-level `body_language`). 120s timeout. |
| `core/api_proxy.py` | `NexxApiProxyView` — authenticated streaming reverse-proxy (`requires_auth = True`) at `/api/nexx_api/{path:.*}` to the Nexx API add-on. Strips hop-by-hop headers, forwards `Authorization`, streams both directions, 502 on upstream error. |
| `core/identity.py` | `resolve_request_user_id(hass_user)` — the only place chat derives `user_id`. Tested in `tests/test_identity.py`. |
| `core/automation_merge.py` | Pure helpers, no HA imports: replace or append an entry (`upsert_entry`), hash of its canonical JSON (`config_hash`), structural check before a write (`check_merge_integrity`), atomic write. |
| `core/ha_primitives.py` | 9 HA primitive operations with standard `{success, data/error}` response format. Used by add-on via tool callback. Every write to `automations.yaml` takes one module-level lock. |
| `core/runtime.py` | `HGAData` dataclass — stores `AddonClient`, instance credentials, per-conversation LLM API map. Type alias `HGAConfigEntry`. |
| `core/voice_session.py` | `HGAVoiceSessionView` — LiveKit JWT generation. HMAC-SHA256 instance signature computation. Token metadata: thread_id, user_id, instance_id, instance_sig (no ha_token — stored server-side). |
| `core/onboarding.py` | Customer onboarding logic, no HA imports: invitation codes (stored as SHA-256 in HA `Store` `nexx_integration.onboarding`, private), field rules, global `FailureLimiter` (10 failures / 10 min), `Onboarding` service (check/register/admin actions), `Recovery` (forgot password: codes in memory as SHA-256). Installer guide: `docs/onboarding/installer.md`. |
| `core/onboarding_ha.py` | `HaAuthOps`: the HA-internal auth calls that create/remove a customer user (same calls as HA's Users screen). Refuses on a box without an owner. Pinned by `tests/test_onboarding_real_ha.py` (needs real HA; skipped in CI). |
| `core/onboarding_views.py` | The four unauthenticated onboarding views (check, register, recover, reset). |
| `onboarding_actions.py` | `setup_onboarding`: store, views, admin-only actions `create_invitation` / `list_invitations` / `revoke_invitation` (response data). Wrapped in try/except in setup so it can't break chat. |
| `manifest.json` | Integration metadata. Version 1.6.1. Dependencies: `conversation`, `http`, `timer`. Requirements: aiofiles, voluptuous-openapi, livekit-api (aiohttp/pyyaml are HA-bundled). |

---

## Configuration

Stored in HA config entry (data + options):

| Key | Required | Default | Description |
|---|---|---|---|
| `addon_url` | Yes | `http://eba3886d-nexx-conversation:5001` | HGA add-on base URL |
| `nexx_api_url` | Yes | `http://eba3886d-nexx-api:3000` | Nexx API add-on base URL (upstream for the `/api/nexx_api` proxy). Set in the user + options config-flow steps. |
| `llm_hass_api` | Yes | `assist` | Which HA LLM API to use for tool schemas |
| `livekit_url` | No | — | LiveKit server WebSocket URL (enables voice mode) |
| `livekit_api_key` | No | — | LiveKit project API key |
| `livekit_api_secret` | No | — | LiveKit project API secret |
| `instance_id` | Auto | Generated UUID | Unique HA instance identifier (persisted on first run) |
| `instance_secret` | Auto | Generated 256-bit hex | Shared secret for HMAC signatures (persisted on first run) |

---

## Development Notes

- The integration runs inside Home Assistant as a custom component under `custom_components/nexx_integration/`
- Python version follows HA Core requirements
- Tests in `tests/` are pure Python. pytest can't collect from the repo root (root `__init__.py` imports HA), so run them directly, e.g. `.venv/bin/python tests/test_identity.py`
- `conversation.py` is deprecated for the mobile app (use `/api/hga/chat` for new features), but the entity is still registered and remains a functional HA Assist conversation agent (e.g. for a Home Assistant Voice device)
- Tool callback endpoint (`/api/hga/tool_callback`) has `requires_auth = False` but checks `_is_privileged` manually (admin / Supervisor)
- Automation validation uses HA internal API `_async_validate_config_item` (prefixed underscore = private API, may break on HA updates)
- All business logic tools (timers, automations, history) are orchestrated in the add-on; the integration only provides raw HA primitives
- HA's own `assist_satellite__broadcast` tool is not passed to the add-on (`prompt_compact.EXCLUDED_TOOLS`): it ignores the broadcast label.
- The TOOL CALLBACK log line redacts spoken message text (`_redact_tool_args`).
- Nexx Panel contract v1: `docs/contracts/panel-contract.md`, fixtures `tests/fixtures/panel-contract.fixtures.json` (copied verbatim into the panel app's tests). Rules in `core/panel_registry.py` (pure).
- Standard callback response format: `{"success": true, "data": {...}}` or `{"success": false, "error": "..."}`

## Releasing

Process: **`RELEASING.md`**.

- **Merging to `main` releases nothing.** Never push a tag as part of a merge.
- Beta `vX.Y.Z-beta.N` → GitHub pre-release, seen only by HACS installs with "Show beta versions" on. Stable `vX.Y.Z` → normal release for everyone. The tag must equal `manifest.json` `version`.
- Betas only to test on a beta box; stable only when a release is asked for. Installing needs the owner's go-ahead (HA restart).
- This repo is **public**: no real house data in code, tests, docs or release notes.

## Project Board

Obsidian Kanban board for tracking tasks across all Nexxteq repos:
`/Users/ruimolefas/Library/Mobile Documents/iCloud~md~obsidian/Documents/The Vault/Running Projects/Nexxteq/Kanban.md`
