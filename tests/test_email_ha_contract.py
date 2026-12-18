"""The boundary with Email HA, spelled as Email HA 2.0 spells it.

The names here are literals on purpose: reading them from ``const`` would let a
wrong domain, event or field name pass.
"""

from datetime import UTC, datetime
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration

from custom_components.email_parcel_tracking.const import DOMAIN

DEVICE_ID = "gmail-account-device"

QUERY_EMAILS_SCHEMA = probatio.Schema(
    {
        probatio.Required("device_id"): cv.string,
        probatio.Optional("label"): cv.string,
        probatio.Optional("query"): cv.string,
        probatio.Optional("max_results", default=50): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=100)
        ),
        probatio.Optional("page_token"): cv.string,
        probatio.Optional("message_id"): probatio.Any(cv.string, [cv.string]),
        probatio.Optional("include_full_body", default=False): cv.boolean,
        probatio.Optional("include_attachments", default=False): cv.boolean,
    }
)

TUBBY_ORDER = {
    "message_id": "18c1a",
    "thread_id": "18c1a",
    "subject": "Order #12345 received",
    "sender_name": "Tubby Toms",
    "sender_email": "info@tubbytoms.com",
    "date": "2026-07-01T08:00:00+00:00",
    "snippet": "Thanks for your order",
    "label_ids": ["INBOX"],
    "body_text": "Thanks for your order",
    "body_html": "<p>Thanks for your order</p>",
    "body_text_derived_from_html": False,
}
ROYAL_MAIL_DISPATCH = {
    "message_id": "18c1b",
    "thread_id": "18c1b",
    "subject": "Your Royal Mail parcel from Tubby Toms Ltd. is on its way",
    "sender_name": "Royal Mail",
    "sender_email": "no-reply@royalmail.com",
    "date": "2026-07-03T08:00:00+00:00",
    "snippet": "Tracking AB123456789GB",
    "label_ids": ["INBOX"],
    "body_text": "Tracking AB123456789GB",
    "body_html": "<p>Tracking AB123456789GB</p>",
    "body_text_derived_from_html": True,
}


@pytest.fixture
def ignore_translations_for_mock_domains() -> list[str]:
    """The stand-in plays Email HA, whose translations are not loaded."""
    return ["email_ha"]


class GmailStandIn:
    """Answer query_emails as Email HA 2.0 does, from a list of messages."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Register the stand-in."""
        mock_integration(hass, MockModule("email_ha"))
        self.messages: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.page_size: int | None = None
        self.fail = False
        hass.services.async_register(
            "email_ha",
            "query_emails",
            self._handle,
            schema=QUERY_EMAILS_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )

    async def _handle(self, call: ServiceCall) -> dict[str, Any]:
        data = dict(call.data)
        self.calls.append(data)
        if "message_id" in data and {"query", "label", "page_token"} & data.keys():
            raise ServiceValidationError(
                translation_domain="email_ha", translation_key="message_id_exclusive"
            )
        if self.fail:
            raise HomeAssistantError(
                translation_domain="email_ha", translation_key="gmail_unreachable"
            )
        if "message_id" in data:
            wanted = data["message_id"]
            ids = [wanted] if isinstance(wanted, str) else wanted
            by_id = {m["message_id"]: m for m in self.messages}
            return {
                "emails": [by_id[i] for i in dict.fromkeys(ids) if i in by_id],
                "next_page_token": None,
            }
        newest_first = sorted(self.messages, key=lambda m: m["date"], reverse=True)
        size = self.page_size or data["max_results"]
        start = int(data.get("page_token", 0))
        end = start + size
        return {
            "emails": newest_first[start:end],
            "next_page_token": str(end) if end < len(newest_first) else None,
        }


def _event(message: dict[str, Any], device_id: str = DEVICE_ID) -> dict[str, Any]:
    return {
        "config_entry_id": "gmail-entry",
        "device_id": device_id,
        "email_address": "someone@example.com",
        "label": "INBOX",
        "message_id": message["message_id"],
        "thread_id": message["thread_id"],
        "subject": message["subject"],
        "sender_name": message["sender_name"],
        "sender_email": message["sender_email"],
        "date": message["date"],
    }


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={"device_id": DEVICE_ID},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_startup_scan_searches_every_parcel_sender(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The scan names the account and asks Gmail for the lookback window."""
    freezer.move_to("2026-12-18 12:00:00+00:00")
    gmail = GmailStandIn(hass)
    gmail.messages = [TUBBY_ORDER, ROYAL_MAIL_DISPATCH]
    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.LOADED
    (call,) = gmail.calls
    assert call["device_id"] == DEVICE_ID
    assert "label" not in call
    assert call["include_full_body"] is True
    since = int(datetime(2026, 11, 18, 12, tzinfo=UTC).timestamp())
    assert call["query"].endswith(f"}} after:{since}")
    assert "from:no-reply@royalmail.com" in call["query"]
    assert "from:info@tubbytoms.com" in call["query"]
    # Newest first from Gmail, and still linked into one parcel.
    (shipment,) = entry.runtime_data.data.values()
    assert shipment.order_number == "TubbyT-12345"
    assert shipment.tracking_number == "AB123456789GB"


async def test_startup_scan_follows_every_page(hass: HomeAssistant) -> None:
    """A scan longer than one page is fetched to the last page."""
    gmail = GmailStandIn(hass)
    gmail.messages = [TUBBY_ORDER, ROYAL_MAIL_DISPATCH]
    gmail.page_size = 1
    entry = await _setup(hass)

    assert [call.get("page_token") for call in gmail.calls] == [None, "1"]
    assert gmail.calls[1]["query"] == gmail.calls[0]["query"]
    (shipment,) = entry.runtime_data.data.values()
    assert shipment.order_number == "TubbyT-12345"
    assert shipment.tracking_number == "AB123456789GB"


async def test_new_parcel_email_is_fetched_by_message_id(hass: HomeAssistant) -> None:
    """A pushed parcel e-mail is fetched alone, with its body, by its ID."""
    gmail = GmailStandIn(hass)
    entry = await _setup(hass)
    gmail.messages = [ROYAL_MAIL_DISPATCH]
    gmail.calls.clear()

    hass.bus.async_fire("email_ha_new_email", _event(ROYAL_MAIL_DISPATCH))
    await hass.async_block_till_done()

    assert gmail.calls == [
        {
            "device_id": DEVICE_ID,
            "message_id": ["18c1b"],
            "include_full_body": True,
            "max_results": 50,
            "include_attachments": False,
        }
    ]
    (shipment,) = entry.runtime_data.data.values()
    assert shipment.tracking_number == "AB123456789GB"


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(_event(ROYAL_MAIL_DISPATCH, "another-account"), id="account"),
        pytest.param(
            {
                **_event(ROYAL_MAIL_DISPATCH),
                "sender_email": "news@example.com",
                "subject": "Which two AI devices should we test next?",
            },
            id="newsletter",
        ),
    ],
)
async def test_other_email_is_not_fetched(
    hass: HomeAssistant, event: dict[str, Any]
) -> None:
    """Another account's e-mail, or one from no parcel sender, costs no fetch."""
    gmail = GmailStandIn(hass)
    await _setup(hass)
    gmail.calls.clear()

    hass.bus.async_fire("email_ha_new_email", event)
    await hass.async_block_till_done()

    assert gmail.calls == []


async def test_failed_fetch_is_retried_with_the_next_email(
    hass: HomeAssistant,
) -> None:
    """A message Gmail failed to return is asked for again with the next one."""
    gmail = GmailStandIn(hass)
    entry = await _setup(hass)
    gmail.messages = [TUBBY_ORDER, ROYAL_MAIL_DISPATCH]

    gmail.fail = True
    hass.bus.async_fire("email_ha_new_email", _event(TUBBY_ORDER))
    await hass.async_block_till_done()
    assert entry.runtime_data.data == {}

    gmail.fail = False
    gmail.calls.clear()
    hass.bus.async_fire("email_ha_new_email", _event(ROYAL_MAIL_DISPATCH))
    await hass.async_block_till_done()

    assert gmail.calls[0]["message_id"] == ["18c1a", "18c1b"]
    (shipment,) = entry.runtime_data.data.values()
    assert shipment.order_number == "TubbyT-12345"
    assert shipment.tracking_number == "AB123456789GB"


async def test_unreachable_gmail_retries_setup(hass: HomeAssistant) -> None:
    """A search Gmail does not answer puts the entry in setup retry."""
    gmail = GmailStandIn(hass)
    gmail.fail = True
    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason is not None
    assert "Email HA could not search the mailbox" in entry.reason
