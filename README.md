# Nexx Integration

Home Assistant custom integration for the **Nexx** smart-home assistant. It
registers a conversation agent that forwards chat and voice to the **Nexx
Conversation** add-on (the AI engine), bridges Home Assistant device/area
context, manages automations and scenes, and issues short-lived voice-session
credentials.

It is the in-Core half of Nexx; the AI engine itself ships separately as a Home
Assistant add-on from the [`nexx-addons`](https://github.com/Nexxteq/nexx-addons)
store.

## Requirements

- Home Assistant **2024.10.0** or newer.
- The **Nexx Conversation** add-on installed and running (from the `nexx-addons`
  store). The add-on holds your own API keys (OpenAI, etc.) — this integration
  stores no provider secrets.

## Install via HACS

1. In HACS, open the three-dot menu → **Custom repositories**.
2. Add `https://github.com/Nexxteq/nexx-integration` with category
   **Integration**.
3. Install **Nexx Integration**, then **restart Home Assistant**.
4. Go to **Settings → Devices & Services → Add Integration → Nexx Integration**.

## Configuration

The config flow asks for:

| Field | Required | Default | Notes |
|-------|----------|---------|-------|
| **Add-on URL** | yes | `http://eba3886d-nexx-conversation:5001` | The Conversation add-on's address. The default is the Supervisor DNS hostname when the add-on is installed from the `nexx-addons` store, and works unchanged on a normal install. Override only if you run the add-on elsewhere. |
| **Nexx API URL** | no | `http://eba3886d-nexx-api:3000` | The Nexx API add-on's address, used by the API proxy (below). The default is the store's Supervisor hostname and works unchanged on a normal install. Override only if you run the API elsewhere. |
| **Assist API** | no | `assist` | Which Home Assistant LLM API the agent may call. |
| **LiveKit URL / key / secret** | no | — | Only for real-time voice. Leave blank for text-only. |

On a test box that installs the add-ons from the beta store
(`https://github.com/Nexxteq/nexx-addons#beta`), the add-ons get different
hostnames: set **Add-on URL** to `http://50186299-nexx-conversation:5001` and
**Nexx API URL** to `http://50186299-nexx-api:3000`. Beta versions of this
integration are GitHub pre-releases; see `RELEASING.md`.

Setup never blocks if the add-on is temporarily unreachable — the entry is
always created so the integration's endpoints register; fix the URL later if
chat stays unavailable.

### Bring your own keys

All provider credentials (OpenAI, Deepgram, LiveKit, …) live in the **Nexx
Conversation add-on's** configuration, not here. This integration only needs to
know where the add-on is.

## Customer accounts

Invite customers to create their own non-admin account from the Nexxteq app (action
`nexx_integration.create_invitation`). Guide: [docs/onboarding/installer.md](docs/onboarding/installer.md).

## API access (single URL)

The Nexx mobile app reaches the **Nexx API** add-on *through* this integration,
at `<your-ha-url>/api/nexx_api/...`. Home Assistant authenticates the request
and the integration forwards it to the API add-on on the internal Supervisor
network. Consequences:

- **You only expose Home Assistant.** Any method works — Nabu Casa, a
  Cloudflare/your-own-domain reverse proxy, DuckDNS, or a plain LAN IP. There is
  **no second `-api` subdomain** and the API add-on needs **no public port**.
- **Works for every household member**, admin or not — it is a normally
  authenticated HA endpoint.
- If you previously exposed a `*-api.<domain>` hostname just for the API, you can
  remove that tunnel/DNS once your app build uses the proxy.

## Auto-update (optional)

An opt-in blueprint is included for users who want the integration to update
itself. Import it from
`blueprints/automation/nexx_integration_autoupdate.yaml`, pick an update window,
and enable it. It is **off by default** and has **no rollback** (in-Core
integrations cannot be rolled back automatically), so leave it off if you prefer
to review each release before updating.

## License

See the repository for license details.
