# Nexx Panel contract (v1)

Between this integration and the Nexx Panel app (a wall tablet running the panel
build of the Nexx app). Pinned by `tests/fixtures/panel-contract.fixtures.json`;
the panel app keeps a verbatim copy of that file in its tests. A change here
changes both sides, and bumps `version`.

## What it does

Each panel becomes an HA `media_player` (`media_player.nexx_panel_<name>`, on a
device "Nexx Panel <name>"), so it can be put in an area, labelled (e.g.
`nexxteq-broadcast`) and played to like any speaker: `tts.speak`,
`media_player.play_media`, the assistant's `broadcast_message`. The panel plays
the audio and shows the message on screen.

## Messages (HA WebSocket, as the panel's own logged-in HA user)

| Command | Fields | Result |
|---|---|---|
| `nexx_integration/panel/register` | `panel_id` (8-64 chars `a-z 0-9 _ -`, random, kept by the panel), `name` (1-40 chars, shown as "Nexx Panel <name>"), `area_id` (optional) | `{panel_id, entity_id}`; `entity_id` is `null` the first time (the entity is still being created) |
| `nexx_integration/panel/subscribe` | `panel_id` | an event subscription; the entity is available while it is open |
| `nexx_integration/panel/ack` | `panel_id`, `announce_id` | the announcement finished playing (entity back to idle) |
| `nexx_integration/panel/unregister` | `panel_id` | removes the panel, its entity and device (owner or an HA admin) |

Event on the subscription:

```json
{"type": "announce", "id": "<announce_id>", "url": "/api/tts_proxy/<token>.mp3", "message": "<text or null>", "announce": true}
```

- `url` is relative to the HA base URL the panel uses (or absolute, already signed when needed).
- `message` is the spoken text when HA knows it (TTS), for the screen; `null` otherwise.
- The panel plays `url`, shows `message` while it plays, then sends `ack` with `announce_id = id`.
- No ack within 120 s: the entity goes back to idle by itself.

## Rules

- Any logged-in HA user can register a panel (the panel user is not an admin). The user who
  registers a `panel_id` owns it: only that user can register it again (rename, move), subscribe,
  ack or unregister it. An HA admin can also unregister it.
- At most 5 panels per user.
- Re-registering keeps the panel's area unless a new `area_id` is sent. The device's area is set
  from `area_id` only while the device has none (an area chosen in HA wins).
- One subscriber per panel: a new subscription replaces the old one.
- Errors (WebSocket error `code`): `invalid_panel_id`, `invalid_name`, `not_owner`,
  `too_many_panels`, `not_registered`, `not_ready`.
- The integration never logs message text.

Storage: `.storage/nexx_integration.panels` (`panel_id`, `name`, `user_id`, `area_id`).
