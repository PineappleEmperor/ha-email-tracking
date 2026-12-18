"""Data coordinator for the Email Parcel Tracking integration."""

from datetime import datetime, timedelta
import logging
from typing import Any, cast, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceNotFound,
    ServiceValidationError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .api import ParsedEmail, classify, parse_email, search_query
from .const import (
    CONF_KEEP_DELIVERED_DAYS,
    CONF_LOOKBACK_DAYS,
    DEFAULT_KEEP_DELIVERED_DAYS,
    DEFAULT_LOOKBACK_DAYS,
    DOMAIN,
    EMAIL_DOMAIN,
    EVENT_NEW_EMAIL,
    KNOWN_SENDERS,
    SERVICE_QUERY_EMAILS,
    STORAGE_KEY,
    STORAGE_VERSION,
    TERMINAL_STATUSES,
)
from .linking import find_match
from .models import Shipment

_LOGGER = logging.getLogger(__name__)

# Email HA caps a page at 100; ten pages bound one scan to 1000 e-mails.
_MAX_RESULTS = 100
_MAX_PAGES = 10
_ISSUE_EMAIL_HA_MISSING = "email_ha_missing"
_ISSUE_SELECT_ACCOUNT = "select_account"

type ParcelTrackingConfigEntry = ConfigEntry[ParcelTrackingCoordinator]


# Push model: each ``email_ha_new_email`` event names one message; a parcel
# sender's message is fetched by its ID. ``_async_update_data`` runs the one-off
# startup scan, a paged Gmail search through ``email_ha.query_emails``.
class ParcelTrackingCoordinator(DataUpdateCoordinator[dict[str, Shipment]]):
    """Aggregate parcel e-mails into a set of tracked shipments."""

    config_entry: ParcelTrackingConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ParcelTrackingConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=None,
        )
        self._store: Store[list[dict[str, str | None]]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY
        )
        self._shipments: dict[str, Shipment] = {}
        # Messages an event named whose fetch failed; retried with the next one.
        self._pending: list[str] = []

    @property
    def device_id(self) -> str | None:
        """The device of the Email HA account to read, once one is chosen."""
        device_id = self.config_entry.data.get(CONF_DEVICE_ID)
        return device_id if isinstance(device_id, str) else None

    @property
    def lookback_days(self) -> int:
        """How far back the startup scan reaches."""
        return int(
            self.config_entry.options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS)
        )

    @property
    def keep_delivered_days(self) -> int:
        """How long a delivered/exception parcel is retained."""
        return int(
            self.config_entry.options.get(
                CONF_KEEP_DELIVERED_DAYS, DEFAULT_KEEP_DELIVERED_DAYS
            )
        )

    async def async_prepare(self) -> None:
        """Load persisted shipments and subscribe to new-email events."""
        self._shipments = {}
        for item in await self._store.async_load() or []:
            shipment = Shipment.from_dict(item)
            if not shipment.uid:
                shipment.uid = ulid_now()
            self._shipments[shipment.uid] = shipment
        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(EVENT_NEW_EMAIL, self._handle_new_email)
        )

    @override
    async def _async_update_data(self) -> dict[str, Shipment]:
        """Perform the startup scan for known parcel senders."""
        if not self.hass.services.has_service(EMAIL_DOMAIN, SERVICE_QUERY_EMAILS):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                _ISSUE_EMAIL_HA_MISSING,
                config_entry_id=self.config_entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=_ISSUE_EMAIL_HA_MISSING,
            )
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="email_ha_unavailable"
            )
        ir.async_delete_issue(self.hass, DOMAIN, _ISSUE_EMAIL_HA_MISSING)
        if self.device_id is None:
            # Migration could not tell which of several accounts was meant.
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                _ISSUE_SELECT_ACCOUNT,
                config_entry_id=self.config_entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=_ISSUE_SELECT_ACCOUNT,
            )
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="account_not_selected"
            )
        ir.async_delete_issue(self.hass, DOMAIN, _ISSUE_SELECT_ACCOUNT)
        self._ingest(await self._search(self._lookback_start()))
        self._prune()
        await self._persist()
        return dict(self._shipments)

    async def async_rescan(self) -> None:
        """Re-scan the mailbox on demand and push the result."""
        self._ingest(await self._search(self._lookback_start()))
        self._prune()
        await self._persist()
        self.async_set_updated_data(dict(self._shipments))

    @callback
    def _handle_new_email(self, event: Event) -> None:
        """Fetch a pushed e-mail from a parcel sender of our account."""
        data = event.data
        if self.device_id is None or data.get("device_id") != self.device_id:
            return
        message_id = data.get("message_id")
        if not isinstance(message_id, str):
            return
        if classify(data.get("sender_email"), data.get("subject")) is None:
            return
        self.config_entry.async_create_task(
            self.hass, self._ingest_message(message_id), "email_parcel_tracking_fetch"
        )

    async def _ingest_message(self, message_id: str) -> None:
        """Fetch one announced e-mail, with any earlier ones that failed."""
        wanted = [*self._pending, message_id]
        try:
            emails, _ = await self._query(
                {"message_id": wanted, "include_full_body": True}
            )
        except UpdateFailed as err:
            # Kept for the next event, which retries them with its own message.
            self._pending = wanted
            _LOGGER.warning("Could not fetch a new e-mail: %s", err)
            return
        self._pending = []
        if self._ingest(emails):
            self._prune()
            await self._persist()
            self.async_set_updated_data(dict(self._shipments))

    def _lookback_start(self) -> datetime:
        """Return the start of the configured lookback window."""
        return dt_util.now() - timedelta(days=self.lookback_days)

    async def _search(self, since: datetime) -> list[dict[str, Any]]:
        """Fetch every e-mail from a known parcel sender since ``since``."""
        query = search_query(KNOWN_SENDERS, since)
        emails: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(_MAX_PAGES):
            payload: dict[str, Any] = {
                "query": query,
                "max_results": _MAX_RESULTS,
                "include_full_body": True,
            }
            if token is not None:
                payload["page_token"] = token
            page, token = await self._query(payload)
            emails.extend(page)
            if token is None:
                break
        else:
            _LOGGER.warning(
                "Stopped the scan after %s e-mails; shorten the lookback to cover"
                " every parcel e-mail in it",
                len(emails),
            )
        return emails

    async def _query(
        self, payload: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Call ``email_ha.query_emails``; return the e-mails and the next page."""
        try:
            response = await self.hass.services.async_call(
                EMAIL_DOMAIN,
                SERVICE_QUERY_EMAILS,
                {"device_id": self.device_id, **payload},
                blocking=True,
                return_response=True,
            )
        except ServiceValidationError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="query_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except (ServiceNotFound, HomeAssistantError) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="query_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if response is None:
            return [], None
        emails = response.get("emails")
        if not isinstance(emails, list):
            # A present-but-malformed response is an upstream contract change,
            # not an empty mailbox — don't silently treat it as "no parcels".
            _LOGGER.warning(
                "Unexpected query_emails response; no 'emails' list present"
            )
            return [], None
        token = response.get("next_page_token")
        # query_emails returns an untyped JSON list of e-mail objects.
        return (
            cast("list[dict[str, Any]]", emails),
            token if isinstance(token, str) and token else None,
        )

    def _ingest(self, emails: list[dict[str, Any]]) -> bool:
        """Parse and link e-mails into the shipment set; return if changed."""
        # Oldest-first, so a retailer confirmation is always ingested before a
        # courier e-mail from later in the same batch; otherwise a courier
        # e-mail processed first finds no confirmation to link against and
        # creates a duplicate parcel.
        ref = dt_util.now().date()
        parsed = [
            p for p in (parse_email(email, ref) for email in emails) if p is not None
        ]
        parsed.sort(key=_by_email_date)
        changed = False
        for item in parsed:
            uid = find_match(
                self._shipments.values(), item.shipment, item.retailer_name
            )
            if uid is not None:
                self._shipments[uid].merge(item.shipment)
            else:
                new_uid = ulid_now()
                item.shipment.uid = new_uid
                self._shipments[new_uid] = item.shipment
            changed = True
        return changed

    def _prune(self) -> None:
        """Drop delivered/exception parcels past the retention window."""
        cutoff = dt_util.now() - timedelta(days=self.keep_delivered_days)
        stale = [
            uid
            for uid, shipment in self._shipments.items()
            if shipment.status in TERMINAL_STATUSES
            and shipment.updated is not None
            and shipment.updated < cutoff
        ]
        for uid in stale:
            del self._shipments[uid]

    async def _persist(self) -> None:
        """Save the current shipment set to the Store."""
        await self._store.async_save(
            [shipment.to_dict() for shipment in self._shipments.values()]
        )


def _by_email_date(item: ParsedEmail) -> datetime:
    """Sort key: the e-mail date, always set on ``shipment.updated``."""
    assert item.shipment.updated is not None
    return item.shipment.updated
