"""Unit tests for the pure classification/parsing logic."""

from datetime import UTC, date, datetime

import pytest

from custom_components.email_parcel_tracking import api
from custom_components.email_parcel_tracking.const import (
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
)
from custom_components.email_parcel_tracking.models import Shipment

REF = date(2026, 7, 4)


def test_classify_known_and_unknown() -> None:
    """Test classify known and unknown."""
    assert api.classify("shipment-tracking@amazon.co.uk", "Dispatched: X") == (
        "Amazon",
        STATUS_DISPATCHED,
    )
    assert api.classify("no-reply@royalmail.com", "is on its way") == (
        "Royal Mail",
        STATUS_DISPATCHED,
    )
    assert api.classify("friend@example.com", "hi") is None
    assert api.classify("shipment-tracking@amazon.co.uk", "unrelated") is None


def test_sender_address_extraction() -> None:
    """Test sender address extraction."""
    assert api.sender_address("Amazon <shipment-tracking@amazon.co.uk>") == (
        "shipment-tracking@amazon.co.uk"
    )
    assert api.sender_address(None) is None


def test_parse_amazon_dispatch() -> None:
    """Test parse amazon dispatch."""
    parsed = api.parse_email(
        {
            "sender_email": "shipment-tracking@amazon.co.uk",
            "subject": "Dispatched: Your order",
            "body_text": "Order 123-4567890-1234567 is on its way",
            "date": "2026-07-04T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.order_number == "123-4567890-1234567"
    assert parsed.shipment.retailer == "Amazon"
    assert parsed.shipment.status == STATUS_DISPATCHED


def test_parse_royal_mail_out_for_delivery_sets_eta_today() -> None:
    """Test parse royal mail out for delivery sets eta today."""
    parsed = api.parse_email(
        {
            "sender_email": "no-reply@royalmail.com",
            "subject": "Your parcel is due to be delivered today",
            "body_text": "Tracking AB123456789GB",
            "date": "2026-07-04T07:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "Royal Mail"
    assert parsed.shipment.status == STATUS_OUT_FOR_DELIVERY
    assert parsed.shipment.eta == REF
    assert parsed.shipment.tracking_number == "AB123456789GB"


def test_parse_eta_skips_non_month_matches() -> None:
    """Test parse eta skips non month matches."""
    # A tracking number ("...7 is") precedes the real date ("6 July"); the
    # parser must scan past the invalid month, not bail on the first match.
    eta = api.parse_eta("order 1234567 is arriving 6 July", REF, STATUS_DISPATCHED)
    assert eta == date(2026, 7, 6)


def test_parse_dpd_out_for_delivery() -> None:
    """Test parse dpd out for delivery."""
    parsed = api.parse_email(
        {
            "sender_email": "yourdelivery@dpd.co.uk",
            "subject": "Your parcel will be delivered today between 10:00 and 12:00",
            "body_text": "Your parcel: 1234 5678 123 123",
            "date": "2026-07-04T06:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "DPD"
    assert parsed.shipment.status == STATUS_OUT_FOR_DELIVERY
    assert parsed.shipment.tracking_number == "1234 5678 123 123"


def test_parse_ups_dispatched() -> None:
    """Test parse ups dispatched."""
    parsed = api.parse_email(
        {
            "sender_email": "mcinfo@ups.com",
            "subject": "UPS Update: Parcel Scheduled for Delivery Tomorrow",
            "body_text": "Tracking 1Z12345E1512345676 details",
            "date": "2026-07-04T06:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "UPS"
    assert parsed.shipment.status == STATUS_DISPATCHED
    assert parsed.shipment.tracking_number == "1Z12345E1512345676"


def test_parse_evri_delivered() -> None:
    """Test parse evri delivered."""
    parsed = api.parse_email(
        {
            "sender_email": "do-not-reply@evri.com",
            "subject": "Evri has successfully delivered your parcel",
            "body_text": "https://www.evri.com/track/parcel/H01ABC1234567890",
            "date": "2026-07-04T06:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "Evri"
    assert parsed.shipment.status == STATUS_DELIVERED
    assert parsed.shipment.tracking_number == "H01ABC1234567890"


def test_parse_tubby_confirmation_sets_order_and_retailer() -> None:
    """Test parse tubby confirmation sets order and retailer."""
    parsed = api.parse_email(
        {
            "sender_email": "info@tubbytoms.com",
            "subject": "Order #12345 received",
            "body_text": "Thanks for your order",
            "date": "2026-07-01T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.retailer == "Tubby Toms"
    assert parsed.shipment.order_number == "TubbyT-12345"
    assert parsed.shipment.tracking_number is None
    assert parsed.shipment.status == STATUS_ORDERED


def test_parse_royalmail_extracts_retailer_mention() -> None:
    """Test parse royalmail extracts retailer mention."""
    parsed = api.parse_email(
        {
            "sender_email": "no-reply@royalmail.com",
            "subject": "Your Royal Mail parcel from Tubby Toms Ltd. is on its way",
            "body_text": "Tracking AB123456789GB",
            "date": "2026-07-04T08:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "Royal Mail"
    assert parsed.shipment.tracking_number == "AB123456789GB"
    assert parsed.retailer_name == "Tubby Toms Ltd."


def test_parse_rave_infers_shipper_from_postage() -> None:
    """Test parse rave infers shipper from postage."""
    parsed = api.parse_email(
        {
            "sender_email": "info@ravecoffee.co.uk",
            "subject": "A shipment from order #778 is on the way",
            "body_text": "Shipping: Royal Mail",
            "date": "2026-07-04T08:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.retailer == "Rave"
    assert parsed.shipment.order_number == "778"
    assert parsed.shipment.courier == "Royal Mail"  # inferred


def test_parse_dates_the_parcel_from_the_email() -> None:
    """The e-mail's own ISO date is used, not the day it is parsed."""
    parsed = api.parse_email(
        {
            "sender_email": "no-reply@royalmail.com",
            "subject": "Your parcel is due to be delivered today",
            "body_text": "Tracking AB123456789GB",
            "body_html": "",
            "date": "2026-06-20T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.updated == datetime(2026, 6, 20, 8, tzinfo=UTC)
    assert parsed.shipment.eta == date(2026, 6, 20)


def test_parse_naive_or_unreadable_date() -> None:
    """A date without an offset is UTC; one that is no date falls back to ref."""
    email = {
        "sender_email": "no-reply@royalmail.com",
        "subject": "Your parcel is on its way",
        "body_text": "Tracking AB123456789GB",
        "body_html": "",
    }
    naive = api.parse_email({**email, "date": "2026-06-20T09:00:00"}, REF)
    unreadable = api.parse_email({**email, "date": "not a date"}, REF)
    assert naive is not None
    assert naive.shipment.updated == datetime(2026, 6, 20, 9, tzinfo=UTC)
    assert unreadable is not None
    assert unreadable.shipment.updated == datetime(2026, 7, 4, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text_key", "html_key"),
    [
        pytest.param("body_html", "body_text", id="multipart"),
        # Email HA 1.2.6 hands a single-part HTML e-mail over as body_text.
        pytest.param("body_text", "body_html", id="single-part"),
    ],
)
def test_parse_html_only_email(text_key: str, html_key: str) -> None:
    """The id is found in the visible text, whichever field holds the HTML."""
    parsed = api.parse_email(
        {
            "sender_email": "NoReply.ODD@dhl.com",
            "subject": "Your Shipment Is On Its Way",
            text_key: (
                "<!DOCTYPE html><html><head><style>.parcel 99999999 {}</style></head>"
                "<body><td>Waybill No.</td><td><b>1234567890</b></td></body></html>"
            ),
            html_key: "",
            "date": "2026-07-04T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.tracking_number == "1234567890"


def test_parse_tracking_number_only_in_a_link() -> None:
    """A courier's own format is also found in an HTML link's address."""
    parsed = api.parse_email(
        {
            "sender_email": "do-not-reply@evri.com",
            "subject": "Evri has successfully delivered your parcel",
            "body_text": "",
            "body_html": (
                '<a href="https://www.evri.com/track/parcel/H01ABC1234567890">Track</a>'
            ),
            "date": "2026-07-04T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.tracking_number == "H01ABC1234567890"


def test_parse_non_parcel_returns_none() -> None:
    """Test parse non parcel returns none."""
    assert (
        api.parse_email(
            {"sender_email": "a@b.com", "subject": "hi", "body_text": ""}, REF
        )
        is None
    )


def test_parse_without_identifier_returns_none() -> None:
    """Test parse without identifier returns none."""
    # Known sender/subject but no order or tracking number -> untrackable.
    assert (
        api.parse_email(
            {
                "sender_email": "shipment-tracking@amazon.co.uk",
                "subject": "Dispatched: Your order",
                "body_text": "no identifiers here",
            },
            REF,
        )
        is None
    )


def test_carrier_label_prefers_courier() -> None:
    """Test carrier label prefers courier."""
    assert Shipment(retailer="Tubby Toms").carrier_label == "Tubby Toms"
    assert (
        Shipment(retailer="Tubby Toms", courier="Royal Mail").carrier_label
        == "Royal Mail"
    )
    assert Shipment().carrier_label is None


def test_merge_fills_ids_and_parties_and_advances_status() -> None:
    """Test merge fills ids and parties and advances status."""
    base = Shipment(
        uid="a",
        order_number="O1",
        retailer="Tubby Toms",
        status=STATUS_ORDERED,
        updated=datetime(2026, 7, 1, tzinfo=UTC),
    )
    base.merge(
        Shipment(
            tracking_number="AB123456789GB",
            courier="Royal Mail",
            status=STATUS_DISPATCHED,
            updated=datetime(2026, 7, 4, tzinfo=UTC),
        )
    )
    assert base.uid == "a"  # identity preserved
    assert base.order_number == "O1"
    assert base.tracking_number == "AB123456789GB"
    assert base.retailer == "Tubby Toms"
    assert base.courier == "Royal Mail"
    assert base.status == STATUS_DISPATCHED
    assert base.updated == datetime(2026, 7, 4, tzinfo=UTC)


def test_parse_dhl_generic_tracking() -> None:
    """Test parse dhl generic tracking."""
    # DHL has no dedicated pattern; the keyword-anchored generic finds the id.
    parsed = api.parse_email(
        {
            "sender_email": "NoReply.ODD@dhl.com",
            "subject": "Your Shipment Is On Its Way",
            "body_text": "Waybill No. 1234567890 for your parcel",
            "date": "2026-07-04T09:00:00+01:00",
        },
        REF,
    )
    assert parsed is not None
    assert parsed.shipment.courier == "DHL"
    assert parsed.shipment.status == STATUS_DISPATCHED
    assert parsed.shipment.tracking_number == "1234567890"


def test_generic_tracking_requires_a_keyword() -> None:
    """Test generic tracking requires a keyword."""
    # An id with no tracking keyword must NOT be mistaken for the parcel id
    # (the old unanchored generic grabbed URL/campaign junk).
    shipment = api.parse_email(
        {
            "sender_email": "NoReply.ODD@dhl.com",
            "subject": "Your Shipment Is On Its Way",
            "body_text": "reference AB1234567890 here",
            "date": "2026-07-04T09:00:00+01:00",
        },
        REF,
    )
    assert shipment is None


def test_parse_eta_rolls_inferred_past_year_forward() -> None:
    """Test parse eta rolls inferred past year forward."""
    # "2 January" seen on 30 December is next year, not a past date.
    eta = api.parse_eta("arriving 2 January", date(2026, 12, 30), STATUS_DISPATCHED)
    assert eta == date(2027, 1, 2)


def test_merge_keeps_newer_timestamp_only() -> None:
    """Test merge keeps newer timestamp only."""
    newer = datetime(2026, 7, 4, tzinfo=UTC)
    s = Shipment(uid="a", status=STATUS_DISPATCHED, updated=newer)
    s.merge(Shipment(updated=datetime(2026, 7, 1, tzinfo=UTC)))
    assert s.updated == newer


def test_shipment_roundtrip_includes_uid_and_dual_ids() -> None:
    """Test shipment roundtrip includes uid and dual ids."""
    s = Shipment(
        uid="u1",
        order_number="O1",
        tracking_number="T1",
        retailer="Amazon",
        courier=None,
        status=STATUS_DELIVERED,
        eta=date(2026, 7, 6),
        updated=datetime(2026, 7, 4, tzinfo=UTC),
    )
    assert Shipment.from_dict(s.to_dict()) == s


def test_search_query_ors_senders_after_a_time() -> None:
    """The Gmail search ORs the senders in braces and starts at Unix seconds."""
    since = datetime(2026, 11, 18, 12, 0, 30, tzinfo=UTC)
    assert (
        api.search_query(("a@x.com", "b@y.com"), since)
        == "{from:a@x.com from:b@y.com} after:1795003230"
    )
