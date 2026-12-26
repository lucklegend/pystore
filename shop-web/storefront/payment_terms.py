"""Whether payment is on and the smallest order it accepts, per currency, read from shop-api.

shop-api owns the rule, so shop-web keeps no copy of the amount. Payment turns on or off only
when shop-api restarts, so a successful answer is cached for CMS_CACHE_SECONDS. A failure is
never cached: `payment_terms` returns None and the next request asks again.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache as default_cache
from django.core.cache.backends.base import BaseCache

from .api import ApiError, ShopApi

PAYMENT_TERMS_CACHE_KEY = "shop-api:payment-terms"


@dataclass(frozen=True)
class CurrencyTerms:
    enabled: bool
    minimum_total: Decimal | None


CURRENCY_OFF = CurrencyTerms(False, None)


@dataclass(frozen=True)
class PaymentTerms:
    """PHP's terms, with SGD's beside them."""

    enabled: bool
    minimum_total: Decimal | None
    sgd: CurrencyTerms = CURRENCY_OFF


def _parse_currency_terms(payload: object) -> CurrencyTerms | None:
    """One currency's {enabled, minimum_total}, or None when the payload isn't that shape."""
    if not isinstance(payload, dict) or "minimum_total" not in payload:
        return None
    enabled = payload.get("enabled")
    minimum = payload.get("minimum_total")
    if not isinstance(enabled, bool) or not (minimum is None or isinstance(minimum, str)):
        return None
    if minimum is None:
        return CurrencyTerms(enabled, None)
    try:
        value = Decimal(minimum)
    except InvalidOperation:
        return None
    return CurrencyTerms(enabled, value) if value.is_finite() else None


def parse_terms(payload: object) -> PaymentTerms | None:
    """The contract's shape as PaymentTerms, or None when the payload isn't that shape.

    PHP is read from the top level. SGD is off unless `currencies` carries well-formed terms for it.
    """
    php = _parse_currency_terms(payload)
    if php is None:
        return None
    currencies = payload.get("currencies")
    sgd = _parse_currency_terms(currencies.get("SGD")) if isinstance(currencies, dict) else None
    return PaymentTerms(php.enabled, php.minimum_total, sgd or CURRENCY_OFF)


def payment_terms(
    api: ShopApi, cache: BaseCache = default_cache, ttl: int | None = None
) -> PaymentTerms | None:
    """The terms, or None when shop-api couldn't say (the caller assumes no minimum, payment on).

    `ttl` defaults to settings.CMS_CACHE_SECONDS, read at call time.
    """
    cached = parse_terms(cache.get(PAYMENT_TERMS_CACHE_KEY))
    if cached is not None:
        return cached
    try:
        payload = api.payment_terms()
    except ApiError:
        return None
    terms = parse_terms(payload)
    if terms is not None:
        cache.set(PAYMENT_TERMS_CACHE_KEY, payload, settings.CMS_CACHE_SECONDS if ttl is None else ttl)
    return terms


def forget_payment_terms(cache: BaseCache = default_cache) -> None:
    """Drop the cached answer, so the next request asks shop-api again."""
    cache.delete(PAYMENT_TERMS_CACHE_KEY)
