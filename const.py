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
DEFAULT_ADDON_URL: Final[str] = "http://localhost:5001"

# Signals for dispatcher (for future use with image/sensor platforms)
SIGNAL_HGA_NEW_LATEST: Final[str] = "hga_new_latest"
SIGNAL_HGA_RECOGNIZED: Final[str] = "hga_recognized"

# Instance isolation keys (stored in config entry data)
CONF_INSTANCE_ID: Final[str] = "instance_id"
CONF_INSTANCE_SECRET: Final[str] = "instance_secret"  # Shared secret for HMAC signatures

# Entity label that gates Assist exposure. Entities carrying this label are
# exposed to the "conversation" assistant; all others are unexposed.
EXPOSE_LABEL: Final[str] = "nexxteq_expose"
