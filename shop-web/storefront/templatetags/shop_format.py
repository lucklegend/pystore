"""Filters for prices and times. Every price in the shop is in PHP, and every time is shown in Manila."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django import template
from django.utils.dateformat import format as format_date
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html

register = template.Library()

DISPLAY_ZONE = ZoneInfo("Asia/Manila")
EMPTY_CELL = "—"
PAYMENT_METHODS = {"card": "card", "gcash": "GCash", "paymaya": "Maya"}


def format_money(value) -> str:
    """₱1,234.50 for anything numeric, an em dash for nothing, and anything else unchanged."""
    if value is None or value == "":
        return EMPTY_CELL
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if not amount.is_finite():
        return str(value)
    try:
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return str(value)
    sign = "-" if amount < 0 else ""
    return f"{sign}₱{abs(amount):,.2f}"


def parse_instant(value) -> datetime | None:
    """An aware datetime from the API's ISO 8601 string, or None if there isn't one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        instant = parse_datetime(value)
    except ValueError:
        return None
    if instant is None:
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


@register.filter
def money(value) -> str:
    return format_money(value)


@register.filter
def local_datetime(value):
    """`<time datetime="…">13 Dec 2026, 3:45 PM</time>` in Manila time, or "" for no value."""
    if value is None or value == "":
        return ""
    instant = parse_instant(value)
    if instant is None:
        return value
    return format_html(
        '<time datetime="{}">{}</time>',
        value,
        format_date(instant.astimezone(DISPLAY_ZONE), "j M Y, g:i A"),
    )


@register.filter
def payment_method(value) -> str:
    """The shopper-facing name of a payment method, or "" for a blank or unknown one."""
    return PAYMENT_METHODS.get(value, "")
