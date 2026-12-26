from functools import partial

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest

from home.cms import EMPTY_NAVIGATION, navigation

from .cart import Cart
from .countries import DEFAULT_CURRENCY
from .currency import SHIPPING_CHOICES, sgd_on, shipping_choice, shopper_currency


def shipping_picker(request: HttpRequest) -> dict | None:
    """What the "Shipping to" strip shows, or None while SGD is off."""
    if not sgd_on(request):
        return None
    return {"choices": SHIPPING_CHOICES, "current": shipping_choice(request.session)}


def shop(request: HttpRequest) -> dict:
    api = getattr(request, "public_api", None)
    menu = navigation(api, cache, settings.CMS_CACHE_SECONDS) if api else EMPTY_NAVIGATION
    return {
        "shop_user": getattr(request, "shop_user", None),
        "cart_count": Cart(request.session).count if hasattr(request, "session") else 0,
        "site_url": menu["home_url"],
        "nav_pages": menu["items"],
        "cms_url": f"{settings.SHOP_API_PUBLIC_URL}/cms/",
        # Called by the template, so a page that shows neither the strip nor a price asks shop-api nothing.
        "shipping_picker": partial(shipping_picker, request) if api else None,
        "shopper_currency": partial(shopper_currency, request) if api else DEFAULT_CURRENCY,
        "shipping_next": request.get_full_path(),
    }
