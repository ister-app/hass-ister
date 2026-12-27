"""Constants for the Ister integration."""

from __future__ import annotations

from datetime import timedelta
import logging

DOMAIN = "ister"
LOGGER = logging.getLogger(__package__)

# The public OIDC client every Ister player uses. It has no secret; the
# device flow below needs PKCE on Keycloak, and PKCE is harmless elsewhere.
OIDC_CLIENT_ID = "ister"
OIDC_SCOPE = "openid"
OIDC_SCOPE_OFFLINE = "offline_access"

CONF_SERVER = "server"
CONF_SERVER_NAME = "server_name"
CONF_SERVER_URL = "server_url"
CONF_OIDC_URL = "oidc_url"
CONF_TOKEN = "token"
CONF_USER_ID = "user_id"

# Presence of a device lives ~60 s on the server and is not pushed, so it is
# polled. Playback state is pushed over the nowPlaying subscription.
DEVICE_POLL_INTERVAL = timedelta(seconds=30)

# The server snaps ?width= to its own buckets; these two are in that list.
THUMBNAIL_WIDTH = 320
ARTWORK_WIDTH = 640

# The server clamps every page to 200 rows. A browse level has no paging in
# Home Assistant, so a level is capped rather than loaded without end.
PAGE_SIZE = 200
MAX_BROWSE_ITEMS = 1000
