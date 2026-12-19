"""Order placement and cancellation, kept out of the views so stock rules live in one place."""
from collections import Counter
from decimal import Decimal
from typing import Iterable, Tuple

from django.db import transaction
from rest_framework.exceptions import ValidationError

from .models import DeliveryAddress, Order, OrderItem, Product
from .payments import (
    BELOW_MINIMUM,
    Gateway,
    close_open_sessions,
    close_session,
    holds_paid_payment,
    reachable_open_sessions,
)

OrderLine = Tuple[int, int]  # (product_id, quantity)


class OrderHoldsPayment(ValidationError):
    """A pending order holds a paid payment, so cancel_order leaves it alone for staff to look at."""

    def __init__(self) -> None:
        super().__init__({"detail": "This order has been paid and can't be cancelled."})


class StockShort(ValidationError):
    """A cancelled order can't take its stock again: some has been sold since."""

    def __init__(self, short: list[str]) -> None:
        super().__init__({"items": short})
        self.short = short


def place_order(
    user, lines: Iterable[OrderLine], address_id: int | None, *, minimum_total: Decimal | None = None
) -> Order:
    """Create a pending order shipping to one of the user's addresses and reserve stock.

    Raises ValidationError if the address is missing or not the user's, if stock runs short, or if
    the total is under `minimum_total`, the least that can be paid online while payment is on.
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

        products = Product.objects.select_for_update().filter(pk__in=quantities, is_active=True)
        by_id = {product.pk: product for product in products}

        missing = set(quantities) - set(by_id)
        if missing:
            raise ValidationError({"items": [f"Product {pk} is not available." for pk in sorted(missing)]})

        short = [
            stock_shortage_message(by_id[pk])
            for pk, quantity in quantities.items()
            if by_id[pk].stock < quantity
        ]
        if short:
            raise ValidationError({"items": short})

        total = sum((by_id[pk].price * quantity for pk, quantity in quantities.items()), Decimal("0.00"))
        if minimum_total is not None and total < minimum_total:
            raise ValidationError({"detail": BELOW_MINIMUM})

        order = Order.objects.create(user=user, **address.snapshot_fields())
        for pk, quantity in quantities.items():
            product = by_id[pk]
            OrderItem.objects.create(order=order, product=product, quantity=quantity, unit_price=product.price)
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


def cancel_order(order: Order, gateway: Gateway | None) -> Order:
    """Cancel a pending order and return the stock it holds.

    The order's open checkout sessions are expired first, so nothing can be paid for what is being
    cancelled. If one has been paid already, the order is paid now and the cancel is refused. So is
    a cancel under a test key while a live session is unpaid (open or recorded expired), since that
    key can't see or expire it.

    A pending order that already holds a paid payment (put back to pending by hand) is refused with
    OrderHoldsPayment, its stock and payments untouched: neither the shopper's Cancel nor the expiry
    job means to reverse a sale.

    Under the order lock the open sessions are read again. A Pay pressed while the first ones were
    being expired records its session under the same lock, so it is seen here, and it is closed once
    the cancel has committed. If it turns out paid, mark_paid flags it for a refund and the cancel stands.
    """
    just_paid = close_open_sessions(order, gateway)
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.status == Order.Status.PAID and just_paid:
            raise ValidationError({"detail": "This order has just been paid and can't be cancelled."})
        if order.status != Order.Status.PENDING:
            raise ValidationError({"detail": "Only pending orders can be cancelled."})
        if holds_paid_payment(order.pk):
            raise OrderHoldsPayment()
        stragglers = [] if gateway is None else list(reachable_open_sessions(order, gateway))
        move_stock(order, Order.Status.CANCELLED)
        order.status = Order.Status.CANCELLED
        order.save(update_fields=["status", "stock_state"])
    # Closed after commit, never under the lock: on SQLite the lock holds every write in the shop.
    if gateway is not None:
        for payment in stragglers:
            close_session(payment, gateway)
    return order
