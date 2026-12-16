"""Whether payment is on and the smallest order it accepts, read from shop-api.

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
class PaymentTerms:
    enabled: bool
    minimum_total: Decimal | None


def parse_terms(payload: object) -> PaymentTerms | None:
    """The contract's shape as PaymentTerms, or None when the payload isn't that shape."""
    if not isinstance(payload, dict) or "minimum_total" not in payload:
        return None
    enabled = payload.get("enabled")
    minimum = payload.get("minimum_total")
    if not isinstance(enabled, bool) or not (minimum is None or isinstance(minimum, str)):
        return None
    if minimum is None:
        return PaymentTerms(enabled, None)
    try:
        value = Decimal(minimum)
    except InvalidOperation:
        return None
    return PaymentTerms(enabled, value) if value.is_finite() else None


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
