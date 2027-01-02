"""Which currency a shopper sees: the "Shipping to" choice while browsing, the delivery address once there is one.

shop-api owns the rule that ties an address's country to a currency, and says whether SGD can be paid at all.
While SGD is off, everything is in PHP. Prices are stored per currency and never converted.
"""
from __future__ import annotations

from typing import NamedTuple

from django.contrib.sessions.backends.base import SessionBase
from django.http import HttpRequest

from .countries import DEFAULT_CURRENCY, country_currencies
from .payment_terms import PaymentTerms, payment_terms

SHIPPING_COUNTRY_KEY = "shipping_country"


class ShippingChoice(NamedTuple):
    country: str
    name: str
    label: str
    currency: str


# What the picker offers. The first is the default.
SHIPPING_CHOICES = (
    ShippingChoice("PH", "Philippines", "Philippines (₱)", "PHP"),
    ShippingChoice("SG", "Singapore", "Singapore (S$)", "SGD"),
)


def shopper_terms(request: HttpRequest) -> PaymentTerms | None:
    """payment_terms(), asked at most once per request so a whole page agrees, even when shop-api can't say."""
    if not hasattr(request, "_payment_terms"):
        request._payment_terms = payment_terms(request.public_api)
    return request._payment_terms


def sgd_on(request: HttpRequest) -> bool:
    """Whether SGD can be paid. Off when shop-api can't say, so the picker never shows before SGD is set up.

    shop-api checks the currency again when the order is placed, so a wrong answer here can't charge a wrong total.
    """
    terms = shopper_terms(request)
    return terms is not None and terms.sgd.enabled


def shipping_choice(session: SessionBase) -> ShippingChoice:
    country = session.get(SHIPPING_COUNTRY_KEY)
    return next((choice for choice in SHIPPING_CHOICES if choice.country == country), SHIPPING_CHOICES[0])


def choose_shipping_country(session: SessionBase, country: str) -> None:
    """Keep a country the picker offers. The current one again, or any other value, writes nothing."""
    offered = any(choice.country == country for choice in SHIPPING_CHOICES)
    if offered and country != shipping_choice(session).country:
        session[SHIPPING_COUNTRY_KEY] = country


def shopper_currency(request: HttpRequest) -> str:
    """The currency the shopper browses in."""
    currency = shipping_choice(request.session).currency
    return currency if currency == DEFAULT_CURRENCY or sgd_on(request) else DEFAULT_CURRENCY


def with_currencies(request: HttpRequest, addresses: list[dict]) -> list[dict]:
    """The addresses, each with the `currency` an order shipped there is in."""
    by_country = country_currencies(request.public_api) if addresses and sgd_on(request) else {}
    return [{**address, "currency": by_country.get(address["country"], DEFAULT_CURRENCY)} for address in addresses]


def price_in(product: dict, currency: str) -> str | None:
    """The product's stored price in this currency, or None if it isn't sold in it."""
    if currency == DEFAULT_CURRENCY:
        return product["price"]
    return product.get("prices", {}).get(currency)
