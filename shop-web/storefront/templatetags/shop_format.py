"""Filters for prices and times. A price is shown in the currency it is stored in, and every time in Manila."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django import template
from django.utils.dateformat import format as format_date
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html

from ..currency import price_in

register = template.Library()
register.filter(price_in)

DISPLAY_ZONE = ZoneInfo("Asia/Manila")
EMPTY_CELL = "—"
CURRENCY_SYMBOLS = {"PHP": "₱", "SGD": "S$"}
PAYMENT_METHODS = {"card": "card", "gcash": "GCash", "paymaya": "Maya", "paynow_online": "PayNow"}


def format_money(value, currency: str = "PHP") -> str:
    """₱1,234.50 or S$1,234.50 for anything numeric, an em dash for nothing, and anything else unchanged.

    A currency without a symbol here is named by its code: 1,234.50 USD.
    """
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
    number = f"{abs(amount):,.2f}"
    symbol = CURRENCY_SYMBOLS.get(currency)
    return f"{sign}{symbol}{number}" if symbol else f"{sign}{number} {currency}"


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
def money(value, currency: str = "PHP") -> str:
    return format_money(value, currency)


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


@register.filter
def payment_provider(currency: str) -> str:
    """Who takes payment for an order in this currency."""
    return "HitPay" if currency == "SGD" else "PayMongo"
