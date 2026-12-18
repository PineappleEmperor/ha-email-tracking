"""Shared test helpers."""

from dataclasses import dataclass, field
from typing import Any

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_parcel_tracking.const import (
    DOMAIN,
    EMAIL_DOMAIN,
    SERVICE_QUERY_EMAILS,
)

# The device of the Email HA account the entry reads.
DEVICE_ID = "email-ha-account-device"

# Royal Mail, out for delivery today, with a tracking number.
RM_OUT_FOR_DELIVERY = {
    "message_id": "rm-ofd",
    "sender_email": "no-reply@royalmail.com",
    "subject": "Your parcel is due to be delivered today",
    "date": "2026-07-04T07:00:00+00:00",
    "body_text": "Tracking AB123456789GB",
}


@dataclass
class Mailbox:
    """What the query_emails stand-in holds, and the calls it answered."""

    emails: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False
    calls: list[dict[str, Any]] = field(default_factory=list)


def register_email_service(
    hass: HomeAssistant, emails: list[dict[str, Any]] | None = None
) -> Mailbox:
    """Register a stand-in for email_ha.query_emails answering from a mailbox."""
    mailbox = Mailbox(emails=list(emails or []))

    async def _handler(call: ServiceCall) -> dict[str, Any]:
        mailbox.calls.append(dict(call.data))
        if mailbox.fail:
            raise HomeAssistantError("Gmail did not answer")
        if "message_id" in call.data:
            wanted = call.data["message_id"]
            ids = [wanted] if isinstance(wanted, str) else list(wanted)
            return {
                "emails": [
                    email
                    for message_id in ids
                    for email in mailbox.emails
                    if email.get("message_id") == message_id
                ],
                "next_page_token": None,
            }
        return {"emails": list(mailbox.emails), "next_page_token": None}

    hass.services.async_register(
        EMAIL_DOMAIN,
        SERVICE_QUERY_EMAILS,
        _handler,
        supports_response=SupportsResponse.ONLY,
    )
    return mailbox


def make_entry(options: dict[str, Any] | None = None) -> MockConfigEntry:
    """Return a current-version entry that reads the test account."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={CONF_DEVICE_ID: DEVICE_ID},
        options=options or {},
        minor_version=2,
    )


async def setup_entry(
    hass: HomeAssistant,
    emails: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Register the mocked boundary and load a config entry."""
    register_email_service(hass, emails)
    entry = make_entry(options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def new_email_event(
    email: dict[str, Any], device_id: str = DEVICE_ID
) -> dict[str, Any]:
    """Build the email_ha_new_email payload Email HA 2.0 fires for ``email``."""
    return {
        "config_entry_id": "email-ha-entry",
        "device_id": device_id,
        "email_address": "someone@example.com",
        "label": "INBOX",
        "message_id": email["message_id"],
        "thread_id": f"thread-{email['message_id']}",
        "subject": email["subject"],
        "sender_name": "",
        "sender_email": email["sender_email"],
        "date": email["date"],
    }
