"""Constants for Nexx Integration (Slim Integration)."""

from __future__ import annotations

from typing import Final

# Integration domain
DOMAIN: Final[str] = "nexx_integration"

# Configuration keys
CONF_ADDON_URL: Final[str] = "addon_url"
CONF_LIVEKIT_URL: Final[str] = "livekit_url"
CONF_LIVEKIT_API_KEY: Final[str] = "livekit_api_key"
CONF_LIVEKIT_API_SECRET: Final[str] = "livekit_api_secret"
# Note: CONF_LLM_HASS_API is imported from homeassistant.const

# Default values
# The integration runs inside HA Core, so "localhost" is HA Core itself, not
# the add-on container. HA add-ons address each other via the Supervisor DNS
# hostname = the full add-on slug with underscores replaced by dashes
# (underscores are invalid in hostnames; the HA OS aiodns/c-ares resolver
# refuses them, so the name MUST use dashes).
# The Nexx Conversation add-on is distributed via the public "nexx-addons"
# store, whose repository slug is a deterministic sha1 prefix of the lowercased
# repo URL -> "eba3886d". Its full slug is therefore "eba3886d_nexx_conversation"
# and its DNS hostname is "eba3886d-nexx-conversation" — the same for every
# install that adds github.com/Nexxteq/nexx-addons. Users who run the add-on
# elsewhere override this via the add-on URL option.
DEFAULT_ADDON_URL: Final[str] = "http://eba3886d-nexx-conversation:5001"

# Configuration key + default for the Nexx API add-on. The app reaches the API
# ONLY through this integration (the /api/nexx_api proxy view), never directly,
# so any HA exposure method works and the API port is never public. The default
# is the API add-on's deterministic Supervisor hostname when installed from the
# public "nexx-addons" store (sha1 prefix "eba3886d", same scheme as the add-on
# URL above). Override for non-store installs.
CONF_NEXX_API_URL: Final[str] = "nexx_api_url"
DEFAULT_NEXX_API_URL: Final[str] = "http://eba3886d-nexx-api:3000"

# Signals for dispatcher (for future use with image/sensor platforms)
SIGNAL_HGA_NEW_LATEST: Final[str] = "hga_new_latest"
SIGNAL_HGA_RECOGNIZED: Final[str] = "hga_recognized"

# Instance isolation keys (stored in config entry data)
CONF_INSTANCE_ID: Final[str] = "instance_id"
CONF_INSTANCE_SECRET: Final[str] = "instance_secret"  # Shared secret for HMAC signatures

# Entity label that gates Assist exposure. Entities carrying this label are
# exposed to the "conversation" assistant; all others are unexposed.
EXPOSE_LABEL: Final[str] = "nexxteq_expose"

# Entity label that marks broadcast targets (card #87). Only entities with this
# label are ever used by the add-on's broadcast_message tool. Created at
# start-up if missing (HA derives the id from the name).
BROADCAST_LABEL_NAME: Final[str] = "nexxteq-broadcast"
BROADCAST_LABEL_ID: Final[str] = "nexxteq_broadcast"
