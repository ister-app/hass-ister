"""The config flow against the fake server."""

from __future__ import annotations

import time
from typing import Any

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ister.const import CONF_SERVER, CONF_TOKEN, CONF_USER_ID, DOMAIN

from .conftest import USER_ID, FakeIster


def entry_for(fake: FakeIster, **token: Any) -> MockConfigEntry:
    """A config entry as the flow would have stored it."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Fake Ister (Alex)",
        unique_id=f"{fake.base}/api|{USER_ID}",
        data={
            "server": fake.base.removeprefix("http://"),
            "server_name": "Fake Ister",
            "server_url": f"{fake.base}/api",
            "oidc_url": f"{fake.base}/oidc/.well-known/openid-configuration",
            "user_id": USER_ID,
            "token": {"access_token": "access-1", "refresh_token": "refresh-1",
                      "expires_at": time.time() + 300} | token,
        },
    )


async def _run_to_end(hass: HomeAssistant, flow_id: str) -> dict[str, Any]:
    """Let the login task finish and step through the progress screens."""
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(flow_id)
    while result["type"] in (FlowResultType.SHOW_PROGRESS, FlowResultType.SHOW_PROGRESS_DONE):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(flow_id)
    return result


async def test_full_flow(hass: HomeAssistant, fake: FakeIster) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["description_placeholders"]["code"] == "ABCD-EFGH"
    assert "user_code=ABCD-EFGH" in result["description_placeholders"]["url"]

    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fake Ister (Alex)"
    assert result["data"][CONF_USER_ID] == USER_ID
    assert result["data"][CONF_TOKEN]["refresh_token"] == "refresh-1"
    assert result["result"].unique_id == f"{fake.base}/api|{USER_ID}"
    await hass.config_entries.async_unload(result["result"].entry_id)


async def test_not_an_ister_server(hass: HomeAssistant, fake: FakeIster) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: f"{fake.base}/oidc"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_ister"}


async def test_provider_without_device_flow(hass: HomeAssistant, fake: FakeIster) -> None:
    fake.device_flow = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    assert result["errors"] == {"base": "device_flow_unsupported"}


async def test_login_denied(hass: HomeAssistant, fake: FakeIster) -> None:
    fake.deny_login = True
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "authorization_failed"


async def test_same_account_twice(hass: HomeAssistant, fake: FakeIster) -> None:
    entry_for(fake).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_second_account_on_the_same_server(hass: HomeAssistant, fake: FakeIster) -> None:
    entry_for(fake).add_to_hass(hass)
    fake.user = {"id": "user-2", "name": "Ander"}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fake Ister (Ander)"
    await hass.config_entries.async_unload(result["result"].entry_id)


async def test_reauth(hass: HomeAssistant, fake: FakeIster) -> None:
    entry = entry_for(fake, access_token="old", refresh_token="revoked", expires_at=0)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN]["refresh_token"] == "refresh-1"
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(entry.entry_id)


async def test_reauth_as_someone_else(hass: HomeAssistant, fake: FakeIster) -> None:
    entry = entry_for(fake)
    entry.add_to_hass(hass)
    fake.user = {"id": "user-2", "name": "Ander"}
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await _run_to_end(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"


async def test_closing_the_dialog_stops_the_polling(hass: HomeAssistant, fake: FakeIster) -> None:
    fake.pending_polls = 10**9
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: fake.base}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    # The test harness fails on a task that is still running at teardown.
    assert not hass.config_entries.flow.async_progress()
