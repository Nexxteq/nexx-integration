# CLAUDE.md — nexxteq-integration

## System Overview

Nexxteq is a smart home system built on Home Assistant, spanning 4 repositories:

- **nexxteq-api** — Node.js/Fastify REST API add-on. Per-user database (SQLite/Drizzle) for scenes, favorites, rooms, devices, FCM tokens. Port 3000.
- **nexxteq-mobile** — Flutter mobile app. Riverpod state, GoRouter navigation, OAuth2 auth. Controls devices, manages scenes, AI chat/voice.
- **nexxteq-addon** — Python/FastAPI add-on. Nexx Integration (HGA) — AI conversation engine using LangChain/LangGraph. Text (HTTP) and voice (LiveKit). Port 5001.
- **nexxteq-integration** — HA custom integration (`nexx_integration`). Bridges HA APIs with HGA add-on. Tool routing, automation management, voice session JWT.

All components run on/connect to a Home Assistant OS instance. The mobile app communicates with HA Core (OAuth2, WebSocket, REST), the Nexx API (CRUD), and the Integration (chat/voice). The Integration forwards AI requests to the Add-on, which calls back for tool execution.

## This Component

HA custom integration (domain: `nexx_integration`). Bridges Home Assistant's native APIs with the HGA add-on. Responsibilities:

- **Tool routing**: Receives tool callback requests from the add-on, dispatches to internal handlers or HA's LLM API
- **Automation management**: CRUD operations on `automations.yaml` — create, search (LLM-powered), modify (via add-on LLM), delete, validate, reload
- **Voice session JWT**: Generates LiveKit access tokens with HMAC-SHA256 instance signatures for security isolation
- **Timer-based actions**: Pool of 5 pre-created timers (`timer.hga_1` to `timer.hga_5`) for "turn on X for Y minutes" scenarios
- **Notification sensors**: Publishes `sensor.nexx_automations_updated` and `sensor.nexx_scenes_updated` for Flutter app state sync
- **All LLM logic stays in the add-on** — this integration is intentionally thin

---

## Architecture

Flat structure under `custom_components/nexx_integration/` (deployed) or repo root (development):

```
nexxteq-integration/
├── __init__.py              # Main module (~1586 LOC). Setup, HTTP views, tool handlers
├── config_flow.py           # Config + Options flow. Validates add-on URL, LiveKit settings
├── conversation.py          # DEPRECATED conversation entity. Use /api/hga/chat instead
├── const.py                 # Constants: DOMAIN, config keys, defaults, signals
├── manifest.json            # Integration metadata. Requirements: aiohttp, aiofiles, pyyaml, voluptuous-openapi, livekit-api
├── translations/
│   └── en.json              # UI strings for config/options flow
└── core/
    ├── __init__.py           # Exports AddonClient, HGAData
    ├── addon_client.py       # HTTP client for add-on API (conversation, image analysis, memory, automation search/modify)
    ├── runtime.py            # HGAData dataclass. Per-conversation LLM API registry
    └── voice_session.py      # HGAVoiceSessionView. LiveKit JWT generation with HMAC-SHA256 signatures
```

---

## Data Flow

### Chat (Text)
```
Flutter app
  → POST /api/hga/chat (HA auth required)
    → Integration registers LLM API for conversation_id
    → Integration forwards to add-on POST /api/conversation
      → Add-on fetches tools from GET /api/hga/tools
      → Add-on calls tools via POST /api/hga/tool_callback/{conversation_id}
        → Integration routes: internal tool OR HA LLM API async_call_tool
      → Add-on returns AI response text
    → Integration unregisters LLM API
  ← JSON { response, conversation_id }
```

### Voice (LiveKit)
```
Flutter app
  → POST /api/hga/voice/session (HA auth required)
    → Integration registers LLM API for conversation_id
    → Integration generates LiveKit JWT with:
        - thread_id, user_id, ha_token
        - instance_id + instance_sig (HMAC-SHA256 proof of origin)
    → Integration returns { livekit_url, token, room_name, conversation_id }
  → Client joins LiveKit room with token
  → LiveKit worker (add-on) uses same tool callback flow as chat
```

### Tool Callback Routing
```
Add-on POST /api/hga/tool_callback/{conversation_id}
  → { tool_name, tool_args }

Internal tools (handled directly):
  - _get_camera_image        → camera.async_get_image → base64
  - _get_automation_yaml     → reads automations.yaml by ID
  - _save_automation_yaml    → validates, replaces in file, reloads
  - add_automation           → validates, appends to file, reloads
  - get_entity_history       → recorder significant states query
  - get_automations          → reads file + add-on LLM semantic search
  - create_timed_action      → finds idle timer, creates stop automation, starts timer
  - list_active_timers       → reports pool status
  - cancel_timed_action      → cancels timer, optionally cleans up automations
  - _notify_scene_change     → updates sensor.nexx_scenes_updated

HA-native tools (delegated to LLM API):
  - Any other tool_name → llm_api.async_call_tool(ToolInput)
  - On-demand LLM API creation if none registered (e.g., agents-playground)
```

---

## Cross-Repo Integration

### Add-on (nexxteq-addon)
- `AddonClient` calls add-on HTTP API at configured URL (default `http://localhost:5001`)
- Endpoints called: `/api/conversation`, `/api/health`, `/api/analyze_image`, `/api/upsert_memory`, `/api/llm/search_automations`, `/api/llm/modify_automation`
- Add-on pulls tools from integration via `GET /api/hga/tools` (includes instance credentials when authenticated)
- Add-on pushes tool calls back via `POST /api/hga/tool_callback/{conversation_id}`

### Mobile App (nexxteq-mobile)
- App calls `POST /api/hga/chat` for text conversations (HA Bearer token auth)
- App calls `POST /api/hga/voice/session` for voice sessions (returns LiveKit connection details)
- App subscribes to `sensor.nexx_automations_updated` and `sensor.nexx_scenes_updated` via HA WebSocket for real-time sync

### HA Core
- LLM API: `llm.async_get_api()` for tool schemas and execution
- Automation: reads/writes `automations.yaml`, validates with `_async_validate_config_item`, reloads via `automation.reload` service
- Recorder: `recorder_history.get_significant_states_with_session` for entity history
- Camera: `camera.async_get_image` for snapshots
- Config entries: stores addon_url, LiveKit settings, instance_id, instance_secret
- Conversation platform: deprecated `HGAConversationEntity` for backward compatibility

### Nexx API (nexxteq-api)
- Scene changes from add-on trigger `_notify_scene_change` tool callback, which updates `sensor.nexx_scenes_updated`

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

### Pull-Based Tool Architecture
- Integration serves tool schemas at `GET /api/hga/tools`
- Add-on fetches tools on-demand (no tools embedded in conversation payload)
- Keeps sensitive data (entity lists, tool schemas) server-side
- Deprecated push model params (ha_tools, ha_callback_url, system_prompt) kept for backward compatibility

### Timer Pool System
- 5 pre-created timer helpers: `timer.hga_1` through `timer.hga_5`
- Two modes: `for_duration` (act now, revert later) and `after_delay` (act after wait)
- Self-cleaning: timer-finished automations fire `hga_automation_cleanup` event to delete themselves
- Orphan cleanup via `/api/hga/timer_cleanup` endpoint

### Notification Sensors
- `sensor.nexx_automations_updated` — set on create/update/delete of automations
- `sensor.nexx_scenes_updated` — set on scene changes via add-on
- Flutter app subscribes via HA WebSocket `state_changed` events

---

## API Endpoints

All registered as `HomeAssistantView` subclasses in `__init__.py` setup:

| Endpoint | Method | Auth | Handler Class | Purpose |
|---|---|---|---|---|
| `/api/hga/tools` | GET | Optional | `HGAToolsView` | Returns HA tool schemas + api_prompt. Instance credentials only with Bearer token. |
| `/api/hga/tool_callback/{conversation_id}` | POST | No | `HGAToolCallbackView` | Receives tool calls from add-on, routes to internal handlers or HA LLM API. |
| `/api/hga/chat` | POST | Yes | `HGAChatView` | Text chat endpoint for Flutter app. Registers LLM API, forwards to add-on, returns response. |
| `/api/hga/voice/session` | POST | Yes | `HGAVoiceSessionView` | Creates LiveKit voice session. Returns JWT, room name, LiveKit URL. |
| `/api/hga/automation/{automation_id}` | DELETE | No | `HGADeleteAutomationView` | Deletes automation by ID from automations.yaml. |
| `/api/hga/timer_cleanup` | POST | No | `HGATimerCleanupView` | Cleans up orphaned HGA timer automations (timers idle/paused/missing). |

---

## Important Files

| File | Description |
|---|---|
| `__init__.py` | Main module (~1586 LOC). All HTTP views, tool handlers, automation YAML management, timer pool, setup/unload. |
| `config_flow.py` | Config flow with add-on URL validation (`/api/health` check). Options flow for reconfiguration. LiveKit settings optional. |
| `conversation.py` | DEPRECATED. Conversation entity implementing `AbstractConversationAgent`. Same flow as `/api/hga/chat` but via HA conversation API. |
| `const.py` | Domain (`nexx_integration`), config keys, defaults (`http://localhost:5001`), signal names, instance isolation keys. |
| `core/addon_client.py` | `AddonClient` — async HTTP client (aiohttp) for add-on. Methods: `conversation`, `health_check`, `analyze_image`, `upsert_memory`, `search_automations`, `modify_automation`. 120s timeout. |
| `core/runtime.py` | `HGAData` dataclass — stores `AddonClient`, instance credentials, per-conversation LLM API map. Type alias `HGAConfigEntry`. |
| `core/voice_session.py` | `HGAVoiceSessionView` — LiveKit JWT generation. HMAC-SHA256 instance signature computation. Token metadata: thread_id, user_id, ha_token, instance_id, instance_sig. |
| `manifest.json` | Integration metadata. Version 1.0.0. Dependencies: `conversation`. Requirements: aiohttp, aiofiles, pyyaml, voluptuous-openapi, livekit-api. |

---

## Configuration

Stored in HA config entry (data + options):

| Key | Required | Default | Description |
|---|---|---|---|
| `addon_url` | Yes | `http://localhost:5001` | HGA add-on base URL |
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
- No tests in this repository currently
- `conversation.py` is kept for backward compatibility but should not be used for new features; use `/api/hga/chat` instead
- Tool callback endpoint (`/api/hga/tool_callback`) does not require HA auth — the add-on authenticates internally
- Automation validation uses HA internal API `_async_validate_config_item` (prefixed underscore = private API, may break on HA updates)
- The `update_automation` tool is a hybrid — handled in the add-on, which calls back for `_get_automation_yaml` and `_save_automation_yaml`
