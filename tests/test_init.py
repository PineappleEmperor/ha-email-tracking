"""Setup, unload and migration tests — mock only the email-ha service boundary."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_parcel_tracking import async_remove_config_entry_device
from custom_components.email_parcel_tracking.const import (
    CONF_LOOKBACK_DAYS,
    DOMAIN,
    EMAIL_DOMAIN,
)

from .helpers import make_entry, register_email_service, setup_entry

AMAZON_EMAIL = {
    "message_id": "amazon-1",
    "sender_email": "shipment-tracking@amazon.co.uk",
    "subject": "Dispatched: Your order",
    "date": "2026-07-04T08:00:00+00:00",
    "body_text": "Order 123-4567890-1234567 is on its way",
}


def _add_email_account(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, name: str
) -> str:
    """Add an Email HA account, as its config entry and device; return the device."""
    account = MockConfigEntry(domain=EMAIL_DOMAIN, title=name)
    account.add_to_hass(hass)
    return device_registry.async_get_or_create(
        config_entry_id=account.entry_id, identifiers={(EMAIL_DOMAIN, name)}
    ).id


def _version_1_1_entry() -> MockConfigEntry:
    """An entry as the Email HA 1.x release stored it."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"folder": "Parcels", CONF_LOOKBACK_DAYS: 14},
        version=1,
        minor_version=1,
    )


async def test_setup_entry_loaded_creates_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """A real config-entry setup loads and ingests the startup scan."""
    entry = await setup_entry(hass, [AMAZON_EMAIL])
    assert entry.state is ConfigEntryState.LOADED
    summary_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_next_delivery"
    )
    assert summary_id is not None
    assert hass.states.get(summary_id).attributes["active_count"] == 1

    coordinator = entry.runtime_data
    uid = next(iter(coordinator.data))
    parcel_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_parcel_{uid}"
    )
    assert parcel_id is not None
    # Per-parcel sensors are opt-in — disabled by default, so no state.
    assert (
        entity_registry.async_get(parcel_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


async def test_setup_retries_without_email_ha(hass: HomeAssistant) -> None:
    """Absent the email_ha service, setup goes to retry (ConfigEntryNotReady)."""
    entry = make_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_entry(hass: HomeAssistant) -> None:
    """A loaded entry unloads cleanly."""
    entry = await setup_entry(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_device_created_and_entities_linked(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Setting up an entry registers a device keyed by the entry id."""
    entry = await setup_entry(hass, [AMAZON_EMAIL])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device is not None


async def test_remove_config_entry_device(hass: HomeAssistant) -> None:
    """Only a stale/foreign device row may be removed, never the live one."""
    entry = make_entry()
    entry.add_to_hass(hass)
    live = dr.DeviceEntry(
        identifiers={(DOMAIN, entry.entry_id)}, config_entry_id=entry.entry_id
    )
    foreign = dr.DeviceEntry(
        identifiers={(DOMAIN, "other")}, config_entry_id=entry.entry_id
    )
    assert await async_remove_config_entry_device(hass, entry, live) is False
    assert await async_remove_config_entry_device(hass, entry, foreign) is True


async def test_migration_picks_the_only_account(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """A 1.1 entry reads the one Email HA account and loses its folder option."""
    device_id = _add_email_account(hass, device_registry, "home")
    mailbox = register_email_service(hass, [AMAZON_EMAIL])
    entry = _version_1_1_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.data == {CONF_DEVICE_ID: device_id}
    assert entry.options == {CONF_LOOKBACK_DAYS: 14}
    assert mailbox.calls[0]["device_id"] == device_id


async def test_migration_with_several_accounts_asks_which(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """With two accounts the entry stops on a repair issue until reconfigured."""
    _add_email_account(hass, device_registry, "home")
    work = _add_email_account(hass, device_registry, "work")
    mailbox = register_email_service(hass, [AMAZON_EMAIL])
    entry = _version_1_1_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.minor_version == 2
    assert CONF_DEVICE_ID not in entry.data
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, "select_account") is not None
    assert mailbox.calls == []

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: work}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, "select_account") is None
    assert mailbox.calls[0]["device_id"] == work
