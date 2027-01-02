"""The "Shipping to" picker, and repricing the cart for another delivery address."""
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_POST

from ..cart_page import DELIVERY_ADDRESS_KEY
from ..currency import choose_shipping_country
from ..decorators import login_redirect
from .auth import safe_next_url
from .shop import parse_whole_number, see_other


@require_POST
def shipping_country(request: HttpRequest) -> HttpResponse:
    """Keep the picked country, then go back to the page the picker was on. A browsing preference only."""
    choose_shipping_country(request.session, request.POST.get("country", ""))
    return see_other(safe_next_url(request, default=reverse("storefront:product_list")))


@require_POST
def cart_deliver_to(request: HttpRequest) -> HttpResponse:
    """Pick a delivery address for this visit and draw the cart again in its currency."""
    cart_url = reverse("storefront:cart")
    if not request.shop_user:
        return login_redirect(request, cart_url, "Please log in to continue.")
    address_id = parse_whole_number(request.POST.get("delivery_address", ""))
    if address_id is None:
        messages.error(request, "Choose a delivery address.")
        return see_other(cart_url)
    request.session[DELIVERY_ADDRESS_KEY] = address_id
    return see_other(f"{cart_url}#cart-prices")
