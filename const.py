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
# hostname, which is the full add-on slug with underscores replaced by dashes.
# The add-on's slug is "nexx_conversation"; as a local add-on its full slug is
# "local_nexx_conversation", so the hostname is "local-nexx-conversation" (all
# dashes). Underscores are invalid in hostnames and the newer HA OS resolver
# (aiodns/c-ares) refuses to resolve them, so the name MUST use dashes.
DEFAULT_ADDON_URL: Final[str] = "http://local-nexx-conversation:5001"

# Signals for dispatcher (for future use with image/sensor platforms)
SIGNAL_HGA_NEW_LATEST: Final[str] = "hga_new_latest"
SIGNAL_HGA_RECOGNIZED: Final[str] = "hga_recognized"

# Instance isolation keys (stored in config entry data)
CONF_INSTANCE_ID: Final[str] = "instance_id"
CONF_INSTANCE_SECRET: Final[str] = "instance_secret"  # Shared secret for HMAC signatures

# Entity label that gates Assist exposure. Entities carrying this label are
# exposed to the "conversation" assistant; all others are unexposed.
EXPOSE_LABEL: Final[str] = "nexxteq_expose"
