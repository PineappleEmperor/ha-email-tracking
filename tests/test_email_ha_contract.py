"""The boundary with Email HA, spelled as Email HA v1.2.6 spells it.

The names here are literals on purpose: reading them from ``const`` would let a
wrong domain, event or field name pass.
"""

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration

from custom_components.email_parcel_tracking.const import DOMAIN

QUERY_EMAILS_SCHEMA = probatio.Schema(
    {
        probatio.Optional("config_entry_id"): cv.string,
        probatio.Optional("folder", default="INBOX"): cv.string,
        probatio.Optional("search_criteria", default="ALL"): cv.string,
        probatio.Optional("max_results", default=50): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=200)
        ),
        probatio.Optional("include_full_body", default=False): cv.boolean,
        probatio.Optional("include_attachments", default=False): cv.boolean,
    }
)

TUBBY_ORDER = {
    "uid": "101",
    "subject": "Order #12345 received",
    "sender_name": "Tubby Toms",
    "sender_email": "info@tubbytoms.com",
    "date": "2026-07-01T09:00:00+01:00",
    "body_text": "Thanks for your order",
    "body_html": "<p>Thanks for your order</p>",
}
ROYAL_MAIL_DISPATCH = {
    "uid": "102",
    "subject": "Your Royal Mail parcel from Tubby Toms Ltd. is on its way",
    "sender_name": "Royal Mail",
    "sender_email": "no-reply@royalmail.com",
    "date": "2026-07-03T09:00:00+01:00",
    "body_text": "Tracking AB123456789GB",
    "body_html": "<p>Tracking AB123456789GB</p>",
}


@pytest.fixture
def ignore_translations_for_mock_domains() -> list[str]:
    """The stand-in plays Email HA, whose translations are not loaded."""
    return ["email_ha"]


def _register(hass: HomeAssistant, mailbox: dict[str, list[dict[str, Any]]]) -> None:
    """Answer every search with the e-mails of the folder it names."""

    async def _handler(call: ServiceCall) -> dict[str, Any]:
        return {"emails": mailbox.get(call.data["folder"], [])}

    hass.services.async_register(
        "email_ha",
        "query_emails",
        _handler,
        schema=QUERY_EMAILS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_startup_scan_links_newest_first_results(hass: HomeAssistant) -> None:
    """Email HA lists the newest e-mail first; the pair is still one parcel."""
    _register(hass, {"INBOX": [ROYAL_MAIL_DISPATCH, TUBBY_ORDER]})
    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.LOADED
    (shipment,) = entry.runtime_data.data.values()
    assert shipment.order_number == "TubbyT-12345"
    assert shipment.tracking_number == "AB123456789GB"


async def test_new_email_is_fetched_from_the_folder_in_the_event(
    hass: HomeAssistant,
) -> None:
    """Email HA may watch another folder than the one the options name."""
    mailbox: dict[str, list[dict[str, Any]]] = {}
    _register(hass, mailbox)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED

    mailbox["INBOX"] = [{**TUBBY_ORDER, "uid": "102"}]
    mailbox["Parcels"] = [ROYAL_MAIL_DISPATCH]
    hass.bus.async_fire(
        "email_ha_new_email",
        {
            "email_address": "someone@example.com",
            "folder": "Parcels",
            "uid": "102",
            "subject": ROYAL_MAIL_DISPATCH["subject"],
            "sender_name": "Royal Mail",
            "sender_email": "no-reply@royalmail.com",
            "date": "2026-07-03T09:00:00+01:00",
        },
    )
    await hass.async_block_till_done()

    (shipment,) = entry.runtime_data.data.values()
    assert shipment.tracking_number == "AB123456789GB"
    assert shipment.order_number is None


async def test_one_event_brings_in_every_email_of_a_batch(hass: HomeAssistant) -> None:
    """Email HA announces only the newest of several e-mails arriving together."""
    mailbox: dict[str, list[dict[str, Any]]] = {}
    _register(hass, mailbox)
    entry = await _setup(hass)

    amazon = {
        "uid": "103",
        "subject": "Dispatched: Your order",
        "sender_name": "Amazon",
        "sender_email": "shipment-tracking@amazon.co.uk",
        "date": "2026-07-03T09:01:00+01:00",
        "body_text": "Order 123-4567890-1234567",
        "body_html": "",
    }
    mailbox["INBOX"] = [amazon, ROYAL_MAIL_DISPATCH]
    hass.bus.async_fire("email_ha_new_email", {"folder": "INBOX", "uid": "103"})
    await hass.async_block_till_done()

    shipments = entry.runtime_data.data.values()
    assert {s.courier or s.retailer for s in shipments} == {"Amazon", "Royal Mail"}


async def test_event_scan_reaches_back_to_the_last_good_scan(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """E-mails missed while Email HA was down or failing are still in the window."""
    mock_integration(hass, MockModule("email_ha"))
    searches: list[str] = []
    failing = False

    async def _handler(call: ServiceCall) -> dict[str, Any]:
        searches.append(" ".join(call.data["search_criteria"].split()[:2]))
        if failing:
            raise ServiceValidationError(
                "IMAP query failed",
                translation_domain="email_ha",
                translation_key="query_failed",
            )
        return {"emails": []}

    hass.services.async_register(
        "email_ha",
        "query_emails",
        _handler,
        schema=QUERY_EMAILS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def _new_email(day: str) -> None:
        freezer.move_to(f"{day} 12:00:00+00:00")
        hass.bus.async_fire("email_ha_new_email", {"folder": "INBOX", "uid": "1"})
        await hass.async_block_till_done()

    freezer.move_to("2026-12-03 12:00:00+00:00")
    await _setup(hass)
    failing = True
    await _new_email("2026-12-08")
    failing = False
    await _new_email("2026-12-09")
    await _new_email("2026-12-10")

    assert searches == [
        "SINCE 03-Nov-2026",
        "SINCE 02-Dec-2026",
        "SINCE 02-Dec-2026",
        "SINCE 08-Dec-2026",
    ]


async def test_several_accounts_say_so_on_the_entry(hass: HomeAssistant) -> None:
    """Email HA refuses a query naming no account when it has several."""
    mock_integration(hass, MockModule("email_ha"))

    async def _handler(call: ServiceCall) -> dict[str, Any]:
        # Email HA gives only the message; the key is for CI's translation check.
        raise ServiceValidationError(
            "Multiple email accounts configured — specify an account.",
            translation_domain="email_ha",
            translation_key="multiple_accounts",
        )

    hass.services.async_register(
        "email_ha",
        "query_emails",
        _handler,
        schema=QUERY_EMAILS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason is not None
    assert "Multiple email accounts configured" in entry.reason
