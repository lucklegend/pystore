"""The country list for address forms, with each country's currency, read from shop-api so both projects share one source.

Only successful payloads are cached. An ApiError reaches the caller on every request,
so an outage ends as soon as shop-api is back rather than after the TTL.
"""
from __future__ import annotations

from django.conf import settings
from django.core.cache import cache as default_cache
from django.core.cache.backends.base import BaseCache

from .api import ShopApi

# Not the earlier "shop-api:countries": a list cached under that key has no currencies.
COUNTRIES_CACHE_KEY = "shop-api:countries-with-currency"
COUNTRIES_TTL = 86400
DEFAULT_CURRENCY = "PHP"


def country_list(api: ShopApi, cache: BaseCache) -> list[dict]:
    countries = cache.get(COUNTRIES_CACHE_KEY)
    if countries is None:
        countries = api.list_countries()
        # A shop-api that doesn't send currencies yet is about to be deployed, so its list isn't kept for a day.
        complete = all("currency" in country for country in countries)
        cache.set(COUNTRIES_CACHE_KEY, countries, COUNTRIES_TTL if complete else settings.CMS_CACHE_SECONDS)
    return countries


def country_choices(api: ShopApi, cache: BaseCache = default_cache) -> list[tuple[str, str]]:
    """(code, name) pairs in the API's order. ApiError propagates."""
    return [(country["code"], country["name"]) for country in country_list(api, cache)]


def country_currencies(api: ShopApi, cache: BaseCache = default_cache) -> dict[str, str]:
    """Each country code's currency while SGD is on. ApiError propagates."""
    return {country["code"]: country.get("currency", DEFAULT_CURRENCY) for country in country_list(api, cache)}
