"""Config and options flow for the Email Parcel Tracking integration."""

from typing import Any, override

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import DeviceSelector, DeviceSelectorConfig
import probatio

from .const import (
    CONF_KEEP_DELIVERED_DAYS,
    CONF_LOOKBACK_DAYS,
    DEFAULT_KEEP_DELIVERED_DAYS,
    DEFAULT_LOOKBACK_DAYS,
    DOMAIN,
    EMAIL_DOMAIN,
)


def email_accounts(hass: HomeAssistant) -> list[str]:
    """Return the device IDs of the configured Email HA accounts."""
    registry = dr.async_get(hass)
    return [
        device.id
        for entry in hass.config_entries.async_entries(EMAIL_DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
    ]


def _account_schema(default: str | None) -> probatio.Schema:
    """Build the form that picks one Email HA account."""
    selector = DeviceSelector(DeviceSelectorConfig(integration=EMAIL_DOMAIN))
    if default is None:
        return probatio.Schema({probatio.Required(CONF_DEVICE_ID): selector})
    return probatio.Schema(
        {probatio.Required(CONF_DEVICE_ID, default=default): selector}
    )


class ParcelTrackingConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial configuration."""

    VERSION = 1
    MINOR_VERSION = 2

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the Email HA account to scan; a single instance."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        accounts = email_accounts(self.hass)
        if not accounts:
            return self.async_abort(reason="no_email_accounts")
        if user_input is not None:
            return self.async_create_entry(
                title="Email Parcel Tracking",
                data={CONF_DEVICE_ID: user_input[CONF_DEVICE_ID]},
            )
        return self.async_show_form(
            step_id="user",
            data_schema=_account_schema(accounts[0] if len(accounts) == 1 else None),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick another Email HA account."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            return self.async_update_reload_and_abort(
                entry, data_updates={CONF_DEVICE_ID: user_input[CONF_DEVICE_ID]}
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_account_schema(entry.data.get(CONF_DEVICE_ID)),
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return ParcelTrackingOptionsFlow()


class ParcelTrackingOptionsFlow(OptionsFlowWithReload):
    """Handle scan and retention options; the entry reloads when they change."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_LOOKBACK_DAYS,
                    default=options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS),
                ): probatio.All(int, probatio.Range(min=1, max=365)),
                probatio.Required(
                    CONF_KEEP_DELIVERED_DAYS,
                    default=options.get(
                        CONF_KEEP_DELIVERED_DAYS, DEFAULT_KEEP_DELIVERED_DAYS
                    ),
                ): probatio.All(int, probatio.Range(min=0, max=90)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
