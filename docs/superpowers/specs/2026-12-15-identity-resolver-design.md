# Identity resolver: one "who is this?" for app chat and Voice PE

Date: 2026-12-15. Status: approved (design). Scope: nexx-integration only.

## Goal

A voice command on a Home Assistant Voice PE identifies the user the same way an
app chat message does, so user-dependent features (memories, scenes, favourites,
logbook attribution) work per user on voice. Experimental stage: a misidentified
voice acting as another user is an accepted risk.

## Current state

The app chat endpoint (`/api/hga/chat`) derives three things from the request's
HA bearer token and passes them downstream:

| # | Value | Consumer |
|---|---|---|
| 1 | `user_id` (authenticated HA user) | add-on: memories |
| 2 | `ha_token` (the bearer token) | add-on scene tools → Nexx API, which resolves the user with HA `auth/current_user` |
| 3 | HA `Context` with the user | `llm.LLMContext` → HA tool calls (permissions, logbook) |

The HA conversation agent (Voice PE path) sends `user_id` from the HA context
(or, since 1.6.5, from Assist Speaker ID), `ha_token=""`, and the context as is.
Scenes therefore fail on voice for everyone.

## Design

### Identity resolver (`core/identity.py`)

```python
@dataclass(frozen=True)
class Identity:
    user_id: str            # "default_user" when unknown
    ha_token: str           # "" when none
    context: Context | None # HA context for LLMContext / tool calls
    source: str             # "token" | "context" | "voice" | "none"
```

- `resolve_request_user_id(hass_user)` stays (app endpoint, unchanged behaviour).
- `identity_from_request(request)`: app chat. `user_id` from `hass_user`,
  `ha_token` from the bearer header, `context` from `hass_context`,
  `source="token"` (or `"none"` without a user). Same values as today.
- `async identity_for_conversation(hass, user_input)`: HA conversation agent.
  1. `user_input.context.user_id` set → that user, `source="context"`.
  2. else Assist Speaker ID recognised a speaker linked to an HA user
     (`core/speaker.py::current_speaker`) → that user, `source="voice"`.
  3. else → `default_user`, `""`, original context, `source="none"`.
  For 1 and 2, `ha_token = await mint_app_token(hass, user_id)` and
  `context = Context(user_id=user_id, parent_id=user_input.context.id)` used
  **only** for the LLMContext (never for HA's conversation/chat session).
- `async mint_app_token(hass, user_id) -> str`: finds the user
  (`hass.auth.async_get_user`), picks the user's refresh tokens with
  `client_id == "https://app.nexxteq.com"` (the Nexxteq app login), not expired,
  most recently used first, and returns
  `hass.auth.async_create_access_token(refresh_token)` (normal tokens expire in
  30 minutes). Inactive user, no such login, or any error → `""`. Never creates
  users or refresh tokens.

### Wiring

- `__init__.py` chat view: replaces its inline user/token/context extraction
  with `identity_from_request`. Downstream calls unchanged.
- `conversation.py`: uses `identity_for_conversation`; passes
  `identity.user_id`, `identity.ha_token`, and `identity.context` (LLMContext)
  like the chat view. Logs `source` and whether a token was minted (never the
  token).
- 1.6.5's automatic "The person speaking is {name}." line is removed;
  `core/speaker.py::extra_prompt` is reduced to forwarding HA's
  `extra_system_prompt`. On the test box, Speaker ID's own prompt option is set
  to empty so the speaker's name is not injected.

### Optionality and safety rules

1. Speaker ID not installed / no speaker / unlinked speaker / lookup error →
   identical to today.
2. No Nexxteq app login for the user → `ha_token=""` → identical to today for
   scenes; memories and tool context still per user.
3. An HA context user always wins over the voice speaker.
4. HA's conversation context user is never replaced (that triggers
   `Unauthorized` in `helpers/chat_session.py`).
5. Tokens are minted per turn, never stored or logged.

### Side effect

Minting updates the app login's `last_used_at` / `last_used_ip` in the user's HA
profile.

## Testing

Unit (`tests/test_identity.py`, by-path loading with HA stubs):
app token; context user; recognised voice; unrecognised voice; Speaker ID
missing; Speaker ID error; voice speaker without linked user; no app login;
expired / other-client tokens ignored; most recent app login chosen; mint error
→ `""`; context user wins over voice.

Live (batcave Voice PE, user Rui):
1. "Create a scene called Voice Test with the cabinet light on" → scene appears
   in Rui's scenes in the app.
2. "Activate Voice Test" → cabinet light on.
3. Logbook shows the light changed by Rui.

## Rollback

HACS → install v1.6.5 (or v1.6.4) → restart HA. Speaker ID prompt option can be
restored to "The person speaking is {name}.".
