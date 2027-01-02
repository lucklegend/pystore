"""What the cart page shows: its lines and total in one currency, the delivery addresses, and what blocks the order."""
from __future__ import annotations

from decimal import Decimal

from django.contrib import messages
from django.http import HttpRequest

from .cart import MAX_QUANTITY, Cart
from .countries import country_choices
from .currency import price_in, sgd_on, shopper_currency, shopper_terms, with_currencies
from .forms import MAX_ADDRESSES, AddressForm, new_address_initial

# The address picked on the cart this visit, by an inline add, Update prices or a checkout that bounced.
DELIVERY_ADDRESS_KEY = "delivery_address"


def preselected_address_id(addresses: list[dict], picked: int | None) -> int | None:
    """This visit's pick while it is still listed, else the default, else the newest address.

    The API lists the default first and the rest newest-updated first.
    """
    if any(address["id"] == picked for address in addresses):
        return picked
    default = next((address for address in addresses if address["is_default"]), None)
    if default is not None:
        return default["id"]
    return addresses[0]["id"] if addresses else None


def cart_products(request: HttpRequest, cart: Cart) -> list[tuple[dict, int]]:
    """Each product still sold, with its quantity. The rest leave the cart, with a warning."""
    lines = cart.lines
    if not lines:
        return []
    ids = ",".join(str(pk) for pk in lines)
    products = request.shop_api.list_products({"ids": ids, "page_size": 100})["results"]
    available = {product["id"]: product for product in products}
    if set(lines) - set(available):
        cart.keep_only(set(available))
        messages.warning(request, "Some items are no longer available and were removed from your cart.")
    return [(available[product_id], quantity) for product_id, quantity in cart.lines.items()]


def priced_item(product: dict, quantity: int, currency: str) -> dict:
    """A cart line. Its price and subtotal are None when the product isn't sold in this currency."""
    price = price_in(product, currency)
    subtotal = None if price is None else Decimal(price) * quantity
    return {"product": product, "quantity": quantity, "price": price, "subtotal": subtotal}


def cart_context(request: HttpRequest, address_form: AddressForm | None = None) -> dict:
    """The cart page's context. address_form is a bound form to show again after a failed inline add."""
    products = cart_products(request, Cart(request.session))
    if not products:
        return {"items": []}

    # Only a logged-in shopper with something to order picks an address.
    addresses = with_currencies(request, request.shop_api.list_addresses()) if request.shop_user else []
    selected_id = preselected_address_id(addresses, request.session.get(DELIVERY_ADDRESS_KEY))
    browsing_currency = shopper_currency(request)
    # The address decides once there is one.
    currency = next((address["currency"] for address in addresses if address["id"] == selected_id), browsing_currency)

    items = [priced_item(product, quantity, currency) for product, quantity in products]
    unavailable = [item for item in items if item["price"] is None]
    subtotals = [item["subtotal"] for item in items if item["subtotal"] is not None]
    # None, not zero, when nothing in the cart has a price.
    total = sum(subtotals, Decimal("0.00")) if subtotals else None
    context = {
        "items": items,
        "unavailable": unavailable,
        "total": total,
        "cart_currency": currency,
        "currency_switched": currency != browsing_currency,
        "sgd_on": sgd_on(request),
        "max_quantity": MAX_QUANTITY,
    }
    if not request.shop_user:
        return context

    # None: shop-api couldn't say. Assume payment is on with no minimum; shop-api still enforces its own.
    terms = shopper_terms(request)
    if terms is not None and currency == "SGD":
        terms = terms.sgd
    minimum = terms.minimum_total if terms is not None else None
    # The total isn't final while a line has no price, so the minimum waits.
    below_minimum = not unavailable and minimum is not None and total < minimum
    if address_form is None:
        initial = new_address_initial(addresses, request.shop_user.get("full_name", ""))
        address_form = AddressForm(initial=initial, countries=country_choices(request.public_api))
    return {
        **context,
        "min_payable": minimum,
        "below_minimum": below_minimum,
        "payment_on": terms is None or terms.enabled,
        "blocked": not addresses or below_minimum or bool(unavailable),
        "addresses": addresses,
        "selected_address_id": selected_id,
        "mixed_currencies": len({address["currency"] for address in addresses}) > 1,
        "address_form": address_form,
        "can_add_address": len(addresses) < MAX_ADDRESSES,
        "max_addresses": MAX_ADDRESSES,
    }
