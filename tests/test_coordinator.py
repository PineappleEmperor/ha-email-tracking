"""Coordinator behaviour: push path, prune, persistence, merge, linking."""

from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.email_parcel_tracking.const import DOMAIN, EVENT_NEW_EMAIL

from .helpers import new_email_event, register_email_service, setup_entry

AMAZON_ORDER = "123-4567890-1234567"


def _email(
    message_id: str, sender: str, subject: str, body: str, date: str
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "sender_email": sender,
        "subject": subject,
        "body_text": body,
        "date": date,
    }


def _amazon(subject: str, date: str) -> dict[str, Any]:
    return _email(
        "amazon-1",
        "shipment-tracking@amazon.co.uk",
        subject,
        f"Order {AMAZON_ORDER}",
        date,
    )


def _summary_state(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    eid = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_next_delivery"
    )
    assert eid is not None
    return str(hass.states.get(eid).attributes["active_count"])


async def test_push_event_ingests_parcel(hass: HomeAssistant) -> None:
    """A new-email event fetches its message and creates a parcel."""
    entry = await setup_entry(hass)
    coord = entry.runtime_data
    assert _summary_state(hass, entry) == "0"

    email = _amazon("Dispatched: order", "2026-07-04T08:00:00+00:00")
    coord_mailbox = register_email_service(hass, [email])
    hass.bus.async_fire(EVENT_NEW_EMAIL, new_email_event(email))
    await hass.async_block_till_done()

    assert coord_mailbox.calls[-1]["message_id"] == ["amazon-1"]
    assert _summary_state(hass, entry) == "1"
    shipments = list(coord.data.values())
    assert len(shipments) == 1
    assert shipments[0].order_number == AMAZON_ORDER


async def test_prune_drops_old_delivered(hass: HomeAssistant) -> None:
    """A delivered parcel older than the retention window is pruned."""
    old = dt_util.now() - timedelta(days=10)
    entry = await setup_entry(
        hass,
        [
            _email(
                "amazon-old",
                "order-update@amazon.co.uk",
                "Delivered: order",
                "Order 111-2222222-3333333",
                old.isoformat(),
            )
        ],
    )
    assert _summary_state(hass, entry) == "0"
    assert entry.runtime_data.data == {}


async def test_persistence_survives_reload(hass: HomeAssistant) -> None:
    """A tracked parcel is restored from the Store after a reload."""
    entry = await setup_entry(
        hass, [_amazon("Dispatched: order", "2026-07-04T08:00:00+00:00")]
    )
    assert _summary_state(hass, entry) == "1"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Mailbox now empty — the parcel must come back from storage, not the scan.
    register_email_service(hass, [])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert _summary_state(hass, entry) == "1"
    shipments = list(entry.runtime_data.data.values())
    assert len(shipments) == 1
    assert shipments[0].order_number == AMAZON_ORDER


async def test_merge_dedupes_same_order(hass: HomeAssistant) -> None:
    """Two e-mails for one order yield a single, advanced parcel."""
    entry = await setup_entry(
        hass,
        [
            _email(
                "amazon-0",
                "auto-confirm@amazon.co.uk",
                "Ordered: order",
                f"Order {AMAZON_ORDER}",
                "2026-07-02T08:00:00+00:00",
            ),
            _amazon("Dispatched: order", "2026-07-04T08:00:00+00:00"),
        ],
    )
    shipments = list(entry.runtime_data.data.values())
    assert len(shipments) == 1
    assert shipments[0].order_number == AMAZON_ORDER
    assert shipments[0].status == "Dispatched"


TUBBY_CONFIRM = _email(
    "tubby-1",
    "info@tubbytoms.com",
    "Order #12345 received",
    "thanks",
    "2026-07-01T08:00:00+00:00",
)
RM_DISPATCH = _email(
    "rm-1",
    "no-reply@royalmail.com",
    "Your Royal Mail parcel from Tubby Toms Ltd. is on its way",
    "Tracking AB123456789GB",
    "2026-07-03T08:00:00+00:00",
)


async def test_ingest_links_confirmation_and_courier(hass: HomeAssistant) -> None:
    """A Tubby Toms confirmation then a Royal Mail dispatch → one parcel."""
    entry = await setup_entry(hass, [TUBBY_CONFIRM, RM_DISPATCH])
    shipments = list(entry.runtime_data.data.values())
    assert len(shipments) == 1
    assert shipments[0].order_number == "TubbyT-12345"
    assert shipments[0].tracking_number == "AB123456789GB"
    assert shipments[0].courier == "Royal Mail"


async def test_ingest_links_regardless_of_batch_order(hass: HomeAssistant) -> None:
    """Same pair with the courier e-mail listed first still yields one parcel."""
    entry = await setup_entry(hass, [RM_DISPATCH, TUBBY_CONFIRM])
    shipments = list(entry.runtime_data.data.values())
    assert len(shipments) == 1
    assert shipments[0].order_number == "TubbyT-12345"
    assert shipments[0].tracking_number == "AB123456789GB"
    assert shipments[0].courier == "Royal Mail"


async def test_multi_shipment_order_yields_two_parcels(hass: HomeAssistant) -> None:
    """One Amazon order split into two shipments stays two parcels."""
    entry = await setup_entry(
        hass,
        [
            _email(
                "amazon-a",
                "shipment-tracking@amazon.co.uk",
                "Dispatched: order",
                f"Order {AMAZON_ORDER} tracking number TRACKAAA11111",
                "2026-07-03T08:00:00+00:00",
            ),
            _email(
                "amazon-b",
                "shipment-tracking@amazon.co.uk",
                "Dispatched: order",
                f"Order {AMAZON_ORDER} tracking number TRACKBBB22222",
                "2026-07-04T08:00:00+00:00",
            ),
        ],
    )
    shipments = list(entry.runtime_data.data.values())
    assert len(shipments) == 2
    assert {s.order_number for s in shipments} == {AMAZON_ORDER}
    assert {s.tracking_number for s in shipments} == {"TRACKAAA11111", "TRACKBBB22222"}
