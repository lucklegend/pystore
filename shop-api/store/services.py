"""Order placement and cancellation, kept out of the views so stock rules live in one place."""
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Iterable, Tuple

from django.db import transaction
from rest_framework.exceptions import ValidationError

from .currency import currency_for_country, price_in
from .models import DeliveryAddress, Order, OrderItem, Payment, Product
from .payments import (
    Gateway,
    below_minimum,
    close_open_sessions,
    close_session,
    holds_paid_payment,
    holds_unsettled_money,
    reachable_open_sessions,
)

NOT_CANCELLABLE = "Only pending orders can be cancelled."
NOT_CLOSED = "We couldn't close this order's payment page, so it wasn't cancelled. Try again in a few minutes."

OrderLine = Tuple[int, int]  # (product_id, quantity)


class TotalChanged(ValidationError):
    """The order would be in another currency, or come to another total, than the shopper was shown."""

    def __init__(self) -> None:
        # The code tells shop-web this refusal from every other 400.
        super().__init__({"detail": "The total has changed since you last saw it.", "code": "total_changed"})


class OrderHoldsPayment(ValidationError):
    """A pending order holds a paid payment, so cancel_order leaves it alone for staff to look at."""

    def __init__(self) -> None:
        super().__init__({"detail": "This order has been paid and can't be cancelled."})


class PaymentStillOpen(ValidationError):
    """A HitPay request of the order couldn't be closed, so it could still be paid once the order was cancelled."""

    def __init__(self) -> None:
        super().__init__({"detail": NOT_CLOSED})


class StockShort(ValidationError):
    """A cancelled order can't take its stock again: some has been sold since."""

    def __init__(self, short: list[str]) -> None:
        super().__init__({"items": short})
        self.short = short


def place_order(
    user,
    lines: Iterable[OrderLine],
    address_id: int | None,
    *,
    minimum_total: Callable[[Order.Currency], Decimal | None] | None = None,
    sgd_enabled: bool = False,
    expected_currency: str | None = None,
    expected_total: Decimal | None = None,
) -> Order:
    """Create a pending order shipping to one of the user's addresses and reserve stock.

    The order is in SGD when it ships to Singapore and `sgd_enabled` is true, and in PHP otherwise.

    Raises ValidationError if the address is missing or not the user's, if a product has no price in the
    order's currency, if stock runs short, or if the total is under what `minimum_total` gives for that
    currency, the least that can be paid online while payment is on. Raises TotalChanged if the currency or
    the total isn't the expected one. An expectation left as None isn't checked.
    """
    quantities = Counter()
    for product_id, quantity in lines:
        quantities[product_id] += quantity
    if not quantities:
        raise ValidationError({"items": ["An order needs at least one item."]})
    # this will check the database for stock availability and reserve it in a transaction
    with transaction.atomic():
        # Scoped to the user, staff included, so nobody can ship to someone else's address.
        # A missing id and a foreign one get the same message, so ids cannot be probed.
        address = None
        if address_id is not None:
            address = DeliveryAddress.objects.filter(pk=address_id, user=user).first()
        if address is None:
            raise ValidationError({"delivery_address": ["Choose one of your delivery addresses."]})

        currency = currency_for_country(address.country.code) if sgd_enabled else Order.Currency.PHP

        products = Product.objects.select_for_update().filter(pk__in=quantities, is_active=True)
        by_id = {product.pk: product for product in products}

        missing = set(quantities) - set(by_id)
        if missing:
            raise ValidationError({"items": [f"Product {pk} is not available." for pk in sorted(missing)]})

        prices = {}
        unpriced = []
        for pk in quantities:
            price = price_in(by_id[pk], currency)
            if price is None:
                unpriced.append(f"{by_id[pk].name} isn't available in Singapore.")
            else:
                prices[pk] = price
        if unpriced:
            raise ValidationError({"items": unpriced})

        short = [
            stock_shortage_message(by_id[pk])
            for pk, quantity in quantities.items()
            if by_id[pk].stock < quantity
        ]
        if short:
            raise ValidationError({"items": short})

        total = sum((prices[pk] * quantity for pk, quantity in quantities.items()), Decimal("0.00"))
        # Before the minimum, so a shopper whose total moved is shown the new one first.
        if (expected_currency is not None and expected_currency != currency) or (
            expected_total is not None and expected_total != total
        ):
            raise TotalChanged()

        minimum = None if minimum_total is None else minimum_total(currency)
        if minimum is not None and total < minimum:
            raise ValidationError({"detail": below_minimum(minimum, currency)})

        order = Order.objects.create(user=user, currency=currency, **address.snapshot_fields())
        for pk, quantity in quantities.items():
            product = by_id[pk]
            OrderItem.objects.create(order=order, product=product, quantity=quantity, unit_price=prices[pk])
            product.stock -= quantity
            product.save(update_fields=["stock", "updated_at"])
    return order


def stock_shortage_message(product: Product) -> str:
    if product.stock == 0:
        return f"No {product.name} left in the stock."
    return f"Only {product.stock} of '{product.name}' left in stock."


def move_stock(order: Order, status: str) -> None:
    """Move the order's stock to where `status` needs it, and record that on the order.

    Cancelling returns stock the order still holds, so it is returned once at most, and never after the goods were
    shipped. Any other status needs the stock, so an order leaving cancelled takes it again, or raises StockShort
    with nothing changed. Shipped is for good: setting the order back to paid doesn't bring the goods back.
    The caller holds the order's lock, and saves the order.
    """
    if status == Order.Status.CANCELLED:
        if order.stock_state == Order.StockState.HELD:
            for product, quantity in locked_products(order):
                product.stock += quantity
                product.save(update_fields=["stock", "updated_at"])
            order.stock_state = Order.StockState.RETURNED
        return
    if order.stock_state == Order.StockState.RETURNED:
        products = locked_products(order)
        short = [stock_shortage_message(product) for product, quantity in products if product.stock < quantity]
        if short:
            raise StockShort(short)
        for product, quantity in products:
            product.stock -= quantity
            product.save(update_fields=["stock", "updated_at"])
        order.stock_state = Order.StockState.HELD
    if status == Order.Status.SHIPPED:
        order.stock_state = Order.StockState.SHIPPED


def locked_products(order: Order) -> list[tuple[Product, int]]:
    """Each product the order has, locked, with how many of it the order has."""
    quantities = Counter()
    for item in OrderItem.objects.filter(order=order):
        quantities[item.product_id] += item.quantity
    products = Product.objects.select_for_update().filter(pk__in=quantities).order_by("pk")
    return [(product, quantities[product.pk]) for product in products]


def holds_open_hitpay_request(order_id: int) -> bool:
    """Whether the order has a HitPay request not recorded as closed, which its shopper may still be able to pay."""
    return Payment.objects.filter(
        order_id=order_id, provider=Payment.Provider.HITPAY, status=Payment.Status.OPEN
    ).exists()


def cancel_order(order: Order, gateway: Gateway | None) -> Order:
    """Cancel a pending order and return the stock it holds.

    The order's open checkout sessions are expired first, so nothing can be paid for what is being
    cancelled. If one has been paid already, the order is paid now and the cancel is refused. So is
    a cancel under a test key while a live session is unpaid (open or recorded expired), since that
    key can't see or expire it.

    A pending order that already holds a paid payment (put back to pending by hand) is refused with
    OrderHoldsPayment, its stock and payments untouched: neither the shopper's Cancel nor the expiry
    job means to reverse a sale. So is one with a payment flagged for staff that may hold money. An order with a
    flagged HitPay payment is refused before HitPay is asked anything: a deleted request could no longer confirm
    the payment. One with a payment in progress is refused with PaymentInProgress.

    Under the order lock the open sessions are read again. A Pay pressed while the first ones were
    being expired records its session under the same lock, so it is seen here, and it is closed once
    the cancel has committed. If it turns out paid, mark_paid flags it for a refund and the cancel stands.
    That holds for PayMongo. An order with a HitPay request still open by then is refused with PaymentStillOpen,
    whether HitPay is off, didn't answer, or the request was only just made: the next try closes it.
    """
    if Payment.objects.filter(order_id=order.pk, provider=Payment.Provider.HITPAY, needs_refund=True).exists():
        if Order.objects.filter(pk=order.pk, status=Order.Status.PENDING).exists():
            raise OrderHoldsPayment()
        raise ValidationError({"detail": NOT_CANCELLABLE})
    just_paid = close_open_sessions(order, gateway)
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.status == Order.Status.PAID and just_paid:
            raise ValidationError({"detail": "This order has just been paid and can't be cancelled."})
        if order.status != Order.Status.PENDING:
            raise ValidationError({"detail": NOT_CANCELLABLE})
        if holds_paid_payment(order.pk) or holds_unsettled_money(order.pk):
            raise OrderHoldsPayment()
        if holds_open_hitpay_request(order.pk):
            raise PaymentStillOpen()
        stragglers = [] if gateway is None else list(reachable_open_sessions(order, gateway))
        move_stock(order, Order.Status.CANCELLED)
        order.status = Order.Status.CANCELLED
        order.save(update_fields=["status", "stock_state"])
    # Closed after commit, never under the lock: on SQLite the lock holds every write in the shop.
    if gateway is not None:
        for payment in stragglers:
            close_session(payment, gateway)
    return order
