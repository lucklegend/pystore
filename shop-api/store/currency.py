"""Which currency an order is in, and what a product costs in it."""
from decimal import Decimal

from .models import Order, Product

SUPPORTED = tuple(Order.Currency)
SYMBOLS = {Order.Currency.PHP: "₱", Order.Currency.SGD: "S$"}


def currency_for_country(code: str) -> Order.Currency:
    """The currency of an order shipped to this ISO 3166-1 alpha-2 country: SGD to Singapore, PHP anywhere else."""
    return Order.Currency.SGD if code == "SG" else Order.Currency.PHP


def price_in(product: Product, currency: Order.Currency) -> Decimal | None:
    """The product's stored price in this currency, or None if it isn't sold in it. Prices are never converted."""
    return {Order.Currency.PHP: product.price, Order.Currency.SGD: product.price_sgd}[currency]
