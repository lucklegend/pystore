"""Small builders for test data, so each test states only the fields it cares about."""
from datetime import timedelta
from decimal import Decimal
from itertools import count

from django.contrib.auth import get_user_model
from django.utils import timezone

from config.fixture_secrets import USER_PASSWORD

from store.models import Category, DeliveryAddress, Order, OrderItem, Payment, Product

_sequence = count(1)


def make_user(username: str | None = None, *, is_staff: bool = False, password: str = USER_PASSWORD):
    name = username or f"user{next(_sequence)}"
    return get_user_model().objects.create_user(
        username=name, email=f"{name}@example.com", password=password, is_staff=is_staff
    )


def make_category(name: str | None = None) -> Category:
    return Category.objects.create(name=name or f"Category {next(_sequence)}")


def make_product(
    name: str | None = None,
    *,
    price: str = "10.00",
    stock: int = 10,
    is_active: bool = True,
    category: Category | None = None,
    description: str = "",
) -> Product:
    return Product.objects.create(
        name=name or f"Product {next(_sequence)}",
        price=Decimal(price),
        stock=stock,
        is_active=is_active,
        category=category,
        description=description,
    )


# Where an order's stock is in each status, for one that went there directly.
STOCK_STATES = {
    Order.Status.SHIPPED: Order.StockState.SHIPPED,
    Order.Status.CANCELLED: Order.StockState.RETURNED,
}


def make_order(user, items: list[tuple[Product, int]], *, status: str = Order.Status.PENDING) -> Order:
    """Build an order directly, bypassing stock reservation."""
    stock_state = STOCK_STATES.get(status, Order.StockState.HELD)
    order = Order.objects.create(user=user, status=status, stock_state=stock_state)
    for product, quantity in items:
        OrderItem.objects.create(order=order, product=product, quantity=quantity, unit_price=product.price)
    return order


def make_address(user, **overrides) -> DeliveryAddress:
    """Build an address directly, bypassing the default rules in store.addresses."""
    fields = {
        "recipient_name": "Juan dela Cruz",
        "phone": "+63 912 345 6789",
        "line1": "12 Mabini Street",
        "city": "Makati",
        "country": "PH",
    }
    return DeliveryAddress.objects.create(user=user, **(fields | overrides))


def make_payment(order: Order, session_id: str, *, status: str = Payment.Status.OPEN, mode: str = Payment.Mode.TEST, age_minutes: int = 0, **overrides) -> Payment:
    """Record a checkout session directly. `age_minutes` back-dates it, so tests can order sessions."""
    fields = {
        "mode": mode,
        "session_id": session_id,
        "checkout_url": f"https://checkout.example/{session_id}",
        "amount": order.total,
        "currency": "PHP",
        "status": status,
    }
    payment = Payment.objects.create(order=order, **(fields | overrides))
    if age_minutes:
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=age_minutes))
        payment.refresh_from_db()
    return payment
