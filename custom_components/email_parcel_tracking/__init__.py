"""The Email Parcel Tracking integration."""

from homeassistant.const import CONF_DEVICE_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.typing import ConfigType

from .config_flow import email_accounts
from .const import DOMAIN
from .coordinator import ParcelTrackingConfigEntry, ParcelTrackingCoordinator
from .services import async_setup_services

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Config-entry-only integration — no YAML configuration keys.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register integration-global services (once per process)."""
    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ParcelTrackingConfigEntry
) -> None:
    """Set up Email Parcel Tracking from a config entry."""
    coordinator = ParcelTrackingCoordinator(hass, entry)
    await coordinator.async_prepare()
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_migrate_entry(
    hass: HomeAssistant, entry: ParcelTrackingConfigEntry
) -> None:
    """Bring a stored entry up to the current version."""
    if entry.version == 1 and entry.minor_version < 2:
        # 1.2: Email HA 2.0 names an account, and each account watches one
        # label, so the folder option goes. With one account it is the one;
        # otherwise setup raises a repair issue until it is reconfigured.
        data = dict(entry.data)
        accounts = email_accounts(hass)
        if len(accounts) == 1:
            data[CONF_DEVICE_ID] = accounts[0]
        options = {k: v for k, v in entry.options.items() if k != "folder"}
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, minor_version=2
        )


async def async_unload_entry(
    hass: HomeAssistant, entry: ParcelTrackingConfigEntry
) -> None:
    """Unload a config entry."""
    # The coordinator, built with config_entry=entry, registers its own shutdown.
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ParcelTrackingConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing only a stale/foreign device row, never the live one."""
    return not any(
        domain == DOMAIN and ident == entry.entry_id
        for domain, ident in device_entry.identifiers
    )
