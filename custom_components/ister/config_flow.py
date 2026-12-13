"""Config flow: server address, then a device-code login."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import queries
from .api import IsterClient, ServerInfo, async_probe_server
from .auth import (
    DeviceAuthorization,
    OidcEndpoints,
    TokenManager,
    async_discover,
    async_start_device_flow,
    async_wait_for_device_token,
)
from .const import (
    CONF_OIDC_URL,
    CONF_SERVER,
    CONF_SERVER_NAME,
    CONF_SERVER_URL,
    CONF_TOKEN,
    CONF_USER_ID,
    DOMAIN,
    LOGGER,
)
from .errors import (
    IsterAuthError,
    IsterConnectionError,
    IsterDeviceFlowUnsupported,
    IsterError,
    IsterNotAServerError,
)


class IsterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an Ister server for one user."""

    VERSION = 1

    def __init__(self) -> None:
        self._server: ServerInfo | None = None
        self._endpoints: OidcEndpoints | None = None
        self._authorization: DeviceAuthorization | None = None
        self._login_task: asyncio.Task[dict[str, Any]] | None = None
        self._token: dict[str, Any] | None = None
        self._user: dict[str, Any] | None = None
        self._failure = "authorization_failed"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the server address and find the server behind it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                self._server = await async_probe_server(session, user_input[CONF_SERVER])
                self._endpoints = await async_discover(session, self._server.oidc_url)
            except IsterNotAServerError:
                errors["base"] = "not_ister"
            except IsterDeviceFlowUnsupported:
                errors["base"] = "device_flow_unsupported"
            except IsterConnectionError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_authorize()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_SERVER): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_authorize(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the login code and wait until the user approved it."""
        assert self._server is not None and self._endpoints is not None
        session = async_get_clientsession(self.hass)

        if self._authorization is None:
            try:
                self._authorization = await async_start_device_flow(session, self._endpoints)
            except IsterDeviceFlowUnsupported as err:
                LOGGER.warning("Device login could not start: %s", err)
                return self.async_abort(reason="device_flow_unsupported")
            except IsterError:
                return self.async_abort(reason="cannot_connect")

        if self._login_task is None:
            self._login_task = self.hass.async_create_task(
                self._async_login(self._server, self._endpoints, self._authorization)
            )

        if self._login_task.done():
            if error := self._login_task.exception():
                self._failure = (
                    "authorization_failed" if isinstance(error, IsterAuthError) else "cannot_connect"
                )
                LOGGER.warning("Login failed: %s", error)
                return self.async_show_progress_done(next_step_id="failed")
            return self.async_show_progress_done(next_step_id="finish")

        return self.async_show_progress(
            step_id="authorize",
            progress_action="wait_for_authorization",
            description_placeholders={
                "url": self._authorization.verification_uri_complete,
                "code": self._authorization.user_code,
                "server": self._server.name,
            },
            progress_task=self._login_task,
        )

    async def _async_login(
        self, server: ServerInfo, endpoints: OidcEndpoints, authorization: DeviceAuthorization
    ) -> dict[str, Any]:
        """Wait for the approval, then ask the server who logged in."""
        session = async_get_clientsession(self.hass)
        token = await async_wait_for_device_token(session, endpoints, authorization)
        tokens = TokenManager(session, server.oidc_url, token)
        client = IsterClient(session, server.server_url, tokens.async_get_access_token)
        self._user = (await client.async_query(queries.ME))["me"]
        self._token = tokens.token
        return token

    @callback
    def async_remove(self) -> None:
        """The dialog was closed: stop polling for a login nobody waits for."""
        if self._login_task is not None and not self._login_task.done():
            self._login_task.cancel()

    async def async_step_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The login did not come through."""
        return self.async_abort(reason=self._failure)

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the entry, or put the new login into the existing one."""
        assert self._server is not None and self._token is not None and self._user is not None
        user_id = str(self._user["id"])
        # One entry per user per server: a household adds the server once per
        # account, because a user only sees and commands their own players.
        await self.async_set_unique_id(f"{self._server.server_url}|{user_id}")
        data = {
            CONF_SERVER: self._server.identifier,
            CONF_SERVER_NAME: self._server.name,
            CONF_SERVER_URL: self._server.server_url,
            CONF_OIDC_URL: self._server.oidc_url,
            CONF_USER_ID: user_id,
            CONF_TOKEN: self._token,
        }
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        self._abort_if_unique_id_configured()
        name = self._user.get("name")
        title = f"{self._server.name} ({name})" if name else self._server.name
        return self.async_create_entry(title=title, data=data)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The stored login stopped working."""
        self._server = ServerInfo(
            identifier=entry_data[CONF_SERVER],
            name=entry_data[CONF_SERVER_NAME],
            oidc_url=entry_data[CONF_OIDC_URL],
            server_url=entry_data[CONF_SERVER_URL],
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm, then run the same device login."""
        assert self._server is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._endpoints = await async_discover(
                    async_get_clientsession(self.hass), self._server.oidc_url
                )
            except IsterDeviceFlowUnsupported:
                errors["base"] = "device_flow_unsupported"
            except IsterError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_authorize()
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"server": self._server.name},
            errors=errors,
        )
