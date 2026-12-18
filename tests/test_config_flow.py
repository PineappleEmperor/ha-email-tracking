"""Tests for the config, reconfigure and options flows."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_parcel_tracking.const import (
    CONF_KEEP_DELIVERED_DAYS,
    CONF_LOOKBACK_DAYS,
    DOMAIN,
    EMAIL_DOMAIN,
)

from .helpers import make_entry, register_email_service


def _add_email_account(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, name: str
) -> str:
    """Add an Email HA account, as its config entry and device; return the device."""
    account = MockConfigEntry(domain=EMAIL_DOMAIN, title=name)
    account.add_to_hass(hass)
    return device_registry.async_get_or_create(
        config_entry_id=account.entry_id, identifiers={(EMAIL_DOMAIN, name)}
    ).id


async def test_user_flow_creates_entry(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """The user step stores the chosen Email HA account."""
    device_id = _add_email_account(hass, device_registry, "home")
    register_email_service(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: device_id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Email Parcel Tracking"
    assert result["data"] == {CONF_DEVICE_ID: device_id}
    assert result["result"].unique_id == DOMAIN


async def test_user_flow_aborts_without_email_accounts(hass: HomeAssistant) -> None:
    """With no Email HA account there is nothing to pick."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_email_accounts"


async def test_single_instance_aborts(hass: HomeAssistant) -> None:
    """A second setup aborts — only one instance is allowed."""
    make_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_changes_account(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Reconfigure swaps the Email HA account the entry reads."""
    work = _add_email_account(hass, device_registry, "work")
    register_email_service(hass)
    entry = make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: work}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_DEVICE_ID] == work


async def test_options_flow(hass: HomeAssistant) -> None:
    """The options flow stores scan/retention settings."""
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_LOOKBACK_DAYS: 14,
            CONF_KEEP_DELIVERED_DAYS: 5,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_LOOKBACK_DAYS: 14, CONF_KEEP_DELIVERED_DAYS: 5}
