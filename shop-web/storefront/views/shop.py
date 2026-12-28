from datetime import datetime, timezone
from urllib.parse import urlsplit

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from ..api import ApiError
from ..cart import Cart
from ..cart_page import DELIVERY_ADDRESS_KEY, cart_context
from ..countries import country_choices
from ..currency import price_in, shopper_currency
from ..decorators import login_redirect, shop_login_required
from ..forms import AddressForm, AddToCartForm, apply_api_errors
from ..payment_terms import forget_payment_terms
from ..session import sign_out
from ..templatetags.shop_format import parse_instant

PRICES_CHANGED = (
    "Your order wasn't placed because the prices changed. Check the new total, then press Place order again."
)
PAYMENT_START_FAILED = "We couldn't start payment just now. Please try again later."
PAYMENT_ATTEMPTS_THROTTLED = "Too many payment attempts in a short time. Wait a minute, then try again."
CANCEL_THROTTLED = "Too many tries to cancel in a short time. Wait a minute, then try again."
PAYMENT_CHECKS_THROTTLED = "Too many payment checks in a short time. Wait a minute, then check again."
PAYMENT_CHECK_FAILED = (
    "We couldn't check your payment just now. If you've paid, it will show on this page once it's confirmed."
)


def see_other(url: str) -> HttpResponse:
    """A 303, so the browser follows a POST with a GET."""
    return HttpResponseRedirect(url, status=303)


def order_url(order_id: int) -> str:
    return reverse("storefront:order_detail", kwargs={"order_id": order_id})


def see_other_order(order_id: int) -> HttpResponse:
    return see_other(order_url(order_id))


def session_expired(request: HttpRequest, order_id: int) -> HttpResponse:
    """The API refused the token. Log in and go on to the order page: the POST-only action URL can't take a GET."""
    sign_out(request.session)
    return login_redirect(request, order_url(order_id), "Your session has expired. Please log in again.")


def https_checkout_url(started: object) -> str | None:
    """The checkout page's URL from the API's answer, or None unless it is a usable https:// URL."""
    url = started.get("checkout_url") if isinstance(started, dict) else None
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.netloc else None


def holds_paid_payment(order: dict) -> bool:
    """A paid payment whose money hasn't gone back to the shopper."""
    payment = order["payment"] or {}
    return payment.get("status") == "paid" and not payment.get("refunded_at")


def is_being_checked(order: dict) -> bool:
    """A pending order with a payment that may have taken money, which the provider couldn't confirm. Staff check it."""
    payment = order["payment"] or {}
    return order["status"] == "pending" and payment.get("status") != "paid" and bool(payment.get("needs_refund"))


def is_refund_due(order: dict) -> bool:
    """A cancelled order that took money, not yet recorded as refunded.

    A payment can be flagged needs_refund without being paid: its money arrived after its page was closed.
    """
    payment = order["payment"] or {}
    if order["status"] != "cancelled" or payment.get("refunded_at"):
        return False
    return payment.get("status") == "paid" or bool(payment.get("needs_refund"))


def payment_state(order: dict, shop_user: dict, now: datetime) -> dict:
    """Whether this shopper can pay the order now. The template can't compare pay_by with the clock.

    `settled` is a pending order that already holds a paid payment, or one staff are checking: it is neither
    payable nor cancellable.
    """
    pay_by = parse_instant(order["pay_by"])
    overdue = order["status"] == "pending" and pay_by is not None and pay_by <= now
    own = order["username"] == shop_user["username"]
    settled = order["status"] == "pending" and (holds_paid_payment(order) or is_being_checked(order))
    payable = order["status"] == "pending" and own and not overdue and not settled
    return {"overdue": overdue, "payable": payable, "settled": settled}


def page_query(request: HttpRequest, page: int) -> str:
    query = request.GET.copy()
    query["page"] = str(page)
    return query.urlencode()


def product_list(request: HttpRequest) -> HttpResponse:
    search = request.GET.get("q", "").strip()
    category = request.GET.get("category", "")
    page = parse_page(request.GET.get("page", "1"))

    params = {"page": page}
    if search:
        params["search"] = search
    if category.isdecimal():
        params["category"] = category

    data = request.shop_api.list_products(params)
    context = {
        "products": data["results"],
        "count": data["count"],
        "categories": request.shop_api.list_categories(),
        "search": search,
        "selected_category": category,
        "page": page,
        "prev_query": page_query(request, page - 1) if data["previous"] else None,
        "next_query": page_query(request, page + 1) if data["next"] else None,
    }
    return render(request, "storefront/product_list.html", context)


def product_detail(request: HttpRequest, product_id: int) -> HttpResponse:
    product = request.shop_api.get_product(product_id)
    context = {"product": product, "price": price_in(product, shopper_currency(request)), "form": AddToCartForm()}
    return render(request, "storefront/product_detail.html", context)


@require_POST
def cart_add(request: HttpRequest, product_id: int) -> HttpResponse:
    form = AddToCartForm(request.POST)
    if form.is_valid():
        product = request.shop_api.get_product(product_id)
        if price_in(product, shopper_currency(request)) is None:
            messages.error(request, f"{product['name']} isn't available in Singapore, so it wasn't added to your cart.")
            return redirect("storefront:product_detail", product_id=product_id)
        Cart(request.session).add(product_id, form.cleaned_data["quantity"])
        messages.success(request, f"Added {product['name']} to your cart.")
    else:
        messages.error(request, "Choose a quantity between 1 and 99.")
    return redirect("storefront:cart")


def parse_whole_number(raw: str) -> int | None:
    """Return raw as an int if it is only decimal digits, or None.

    isdecimal() rather than isdigit(): isdigit() also accepts characters such as "²" that int()
    rejects. A digit string past Python's int-conversion limit (4300 digits) is None too.
    """
    if not raw.isdecimal():
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def parse_page(raw: str) -> int:
    """Return the requested page number, or 1 if it isn't a positive whole number."""
    page = parse_whole_number(raw)
    return page if page else 1


def cart_detail(request: HttpRequest) -> HttpResponse:
    return render(request, "storefront/cart.html", cart_context(request))


@require_POST
def cart_address_add(request: HttpRequest) -> HttpResponse:
    if not request.shop_user:
        return login_redirect(request, reverse("storefront:cart"), "Please log in to continue.")
    form = AddressForm(request.POST, countries=country_choices(request.public_api))
    if form.is_valid():
        try:
            saved = request.shop_api.create_address(form.to_payload())
        except ApiError as error:
            if error.status != 400:
                raise
            apply_api_errors(form, error)
        else:
            request.session[DELIVERY_ADDRESS_KEY] = saved["id"]
            message = f"Added {saved['label_display']} address and selected it for this order."
            if saved["is_default"]:
                message += " It's now your default."
            messages.success(request, message)
            return redirect("storefront:cart")

    messages.error(request, "We couldn't save that address. Check the details below.")
    # The label radios are skipped: the attribute would land on all three.
    first_error = next((name for name in form.errors if name in form.fields and name != "label"), None)
    if first_error:
        form.fields[first_error].widget.attrs["autofocus"] = True
    # This URL takes no GET, so the "Shipping to" picker goes back to the cart's own.
    context = {**cart_context(request, address_form=form), "shipping_next": reverse("storefront:cart")}
    return render(request, "storefront/cart.html", context)


@require_POST
def cart_update(request: HttpRequest, product_id: int) -> HttpResponse:
    quantity = parse_whole_number(request.POST.get("quantity", ""))
    if quantity is None:
        messages.error(request, "Quantity must be a whole number.")
    else:
        Cart(request.session).set(product_id, quantity)
    return redirect("storefront:cart")


@require_POST
def cart_remove(request: HttpRequest, product_id: int) -> HttpResponse:
    Cart(request.session).remove(product_id)
    return redirect("storefront:cart")


@require_POST
def checkout(request: HttpRequest) -> HttpResponse:
    if not request.shop_user:
        return login_redirect(request, reverse("storefront:cart"), "Please log in to check out. Your cart is saved.")
    cart = Cart(request.session)
    if not cart.lines:
        messages.info(request, "Your cart is empty.")
        return redirect("storefront:cart")
    address_id = parse_whole_number(request.POST.get("delivery_address", ""))
    if address_id is None:
        messages.error(request, "Choose a delivery address.")
        return redirect("storefront:cart")
    # Kept so the cart still shows this address picked if the API turns the order down.
    request.session[DELIVERY_ADDRESS_KEY] = address_id
    # What the page showed. shop-api refuses the order if either no longer holds.
    shown = {name: request.POST[name] for name in ("expected_currency", "expected_total") if request.POST.get(name)}
    try:
        order = request.shop_api.create_order(cart.lines, address_id, **shown)
    except ApiError as error:
        if error.status != 400:
            raise
        if error.code == "total_changed":
            # The cached terms may be what the page got wrong, so the cart is drawn again from fresh ones.
            forget_payment_terms()
            messages.warning(request, PRICES_CHANGED)
        else:
            messages.error(request, error.message)
        return redirect("storefront:cart")
    cart.clear()
    request.session.pop(DELIVERY_ADDRESS_KEY, None)
    order_id = order["id"]
    # No flash on the way to PayMongo: it would wait in the session and show on whatever page opens next.
    reason = "You can pay from this page."
    try:
        checkout_url = https_checkout_url(request.shop_api.start_payment(order_id))
    except ApiError as error:
        checkout_url = None
        if error.status == 400:
            reason = error.message
    if checkout_url:
        return see_other(checkout_url)
    messages.warning(request, f"Order #{order_id} is placed, but we couldn't start payment. {reason}")
    return see_other_order(order_id)


@shop_login_required
def order_list(request: HttpRequest) -> HttpResponse:
    page = parse_page(request.GET.get("page", "1"))
    data = request.shop_api.list_orders(page)
    now = datetime.now(timezone.utc)
    orders = [{**order, "payable": payment_state(order, request.shop_user, now)["payable"]} for order in data["results"]]
    context = {
        "orders": orders,
        "prev_query": page_query(request, page - 1) if data["previous"] else None,
        "next_query": page_query(request, page + 1) if data["next"] else None,
    }
    return render(request, "storefront/order_list.html", context)


@shop_login_required
def order_detail(request: HttpRequest, order_id: int) -> HttpResponse:
    order = request.shop_api.get_order(order_id)
    return render(
        request,
        "storefront/order_detail.html",
        {
            "order": order,
            "refund_due": is_refund_due(order),
            **payment_state(order, request.shop_user, datetime.now(timezone.utc)),
        },
    )


@require_POST
def order_cancel(request: HttpRequest, order_id: int) -> HttpResponse:
    if not request.shop_user:
        return login_redirect(request, order_url(order_id), "Please log in to continue.")
    try:
        request.shop_api.cancel_order(order_id)
    except ApiError as error:
        if error.status == 401:
            return session_expired(request, order_id)
        if error.status != 400 and not error.is_throttled:
            raise
        messages.error(request, CANCEL_THROTTLED if error.is_throttled else error.message)
    else:
        messages.success(request, f"Order #{order_id} was cancelled.")
    return redirect("storefront:order_detail", order_id=order_id)


@require_POST
def order_pay(request: HttpRequest, order_id: int) -> HttpResponse:
    if not request.shop_user:
        return login_redirect(request, order_url(order_id), "Please log in to continue.")
    try:
        checkout_url = https_checkout_url(request.shop_api.start_payment(order_id))
    except ApiError as error:
        if error.status == 401:
            return session_expired(request, order_id)
        if error.status == 404:
            raise
        if error.status == 400:
            messages.error(request, error.message)
        elif error.is_throttled:
            messages.error(request, PAYMENT_ATTEMPTS_THROTTLED)
        else:
            messages.error(request, PAYMENT_START_FAILED)
        return see_other_order(order_id)
    if checkout_url is None:
        messages.error(request, PAYMENT_START_FAILED)
        return see_other_order(order_id)
    return see_other(checkout_url)


def payment_return_message(order: dict, left_the_page: bool) -> tuple[int, str]:
    """The flash level and text for an order the server has just checked with PayMongo."""
    order_id = order["id"]
    if order["status"] in ("paid", "shipped"):
        return messages.SUCCESS, f"Thanks! Order #{order_id} is paid."
    if order["status"] == "cancelled":
        if (order["payment"] or {}).get("refunded_at"):
            return messages.INFO, f"Order #{order_id} was cancelled, and your payment has been refunded."
        if is_refund_due(order):
            return messages.WARNING, f"Order #{order_id} was cancelled, and we'll refund your payment."
        return messages.INFO, f"Order #{order_id} was cancelled, so there's nothing to pay."
    if holds_paid_payment(order):
        return messages.INFO, (
            f"We've received your payment for order #{order_id}. We're checking the order and will update it soon."
        )
    if is_being_checked(order):
        return messages.INFO, f"We're checking a payment for order #{order_id} and will update it soon."
    if left_the_page:
        return messages.INFO, f"You left the payment page. Order #{order_id} is still waiting for payment."
    return messages.INFO, (
        f"We haven't received your payment for order #{order_id} yet. "
        "If you've just paid, it can take a minute to show here."
    )


@shop_login_required
def order_payment_return(request: HttpRequest, order_id: int) -> HttpResponse:
    """Where PayMongo sends the shopper back. The status comes from the server-side check, never the URL.

    ?from=cancel only picks the wording for an order that is still unpaid.
    """
    try:
        order = request.shop_api.check_payment(order_id)
    except ApiError as error:
        if error.status in (401, 404):
            raise
        messages.error(request, PAYMENT_CHECKS_THROTTLED if error.is_throttled else PAYMENT_CHECK_FAILED)
    else:
        level, text = payment_return_message(order, left_the_page=request.GET.get("from") == "cancel")
        messages.add_message(request, level, text)
    return see_other_order(order_id)
