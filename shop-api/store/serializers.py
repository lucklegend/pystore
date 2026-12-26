from django_countries import countries
from rest_framework import serializers

from .currency import SUPPORTED, price_in
from .models import Category, DeliveryAddress, Order, OrderItem, Payment, Product


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name"]


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.SerializerMethodField()
    # The price in every currency, null where the product isn't sold in it. `price` is the PHP one.
    prices = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "description",
            "price",
            "price_sgd",
            "prices",
            "stock",
            "image_url",
            "is_active",
            "category",
            "category_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def get_category_name(self, product: Product) -> str | None:
        return product.category.name if product.category else None

    def get_prices(self, product: Product) -> dict[str, str | None]:
        prices = {currency.value: price_in(product, currency) for currency in SUPPORTED}
        # Strings, as `price` is.
        return {code: None if price is None else f"{price:.2f}" for code, price in prices.items()}


class DeliveryAddressSerializer(serializers.ModelSerializer):
    """A saved address. The owner and the default and cap rules are not here: see store.addresses.

    `user` stays out of `fields`, so it can't be written, and DRF builds no validator from the
    one-default-per-user constraint (which would block moving the default).
    """

    # Exactly an alpha-2 code from /api/countries/. django-countries' own CountryField also takes
    # names, alpha-3 and numeric codes, and lets {}, [] or 0 through as an empty country.
    country = serializers.ChoiceField(choices=list(countries))
    label_display = serializers.CharField(read_only=True)
    country_display = serializers.CharField(source="country.name", read_only=True)

    class Meta:
        model = DeliveryAddress
        fields = [
            "id",
            "label",
            "custom_label",
            "label_display",
            "is_default",
            "recipient_name",
            "phone",
            "line1",
            "line2",
            "city",
            "region",
            "postcode",
            "country",
            "country_display",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, attrs: dict) -> dict:
        # The label this save ends with: a PATCH that leaves it out keeps the saved one.
        if "label" in attrs:
            label = attrs["label"]
        elif self.instance is not None:
            label = self.instance.label
        else:
            label = DeliveryAddress.Label.HOME
        if label != DeliveryAddress.Label.OTHER:
            attrs["custom_label"] = ""
        return attrs


class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ["id", "product", "product_name", "quantity", "unit_price", "subtotal"]


class PaymentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = ["status", "method", "paid_at", "provider_payment_id", "needs_refund", "refunded_at"]


def payment_rank(payment: Payment, order: Order) -> int:
    """Which payment the order shows: the lowest rank wins.

    0 paid and unrefunded, the one that paid the order (after a double press, over a flagged second payment);
    1 paid, unrefunded and flagged for a refund; 2 flagged without being confirmed paid, unless the order is
    paid or shipped, since it stops a pending order from being paid; 3 an open session, only while the order is
    pending, so a new session beats a refunded payment there but a cancelled order still reports its refund;
    4 paid and refunded; 5 anything else.
    """
    if payment.status == Payment.Status.PAID:
        if payment.refunded_at is not None:
            return 4
        return 1 if payment.needs_refund else 0
    if payment.needs_refund and order.status in (Order.Status.PENDING, Order.Status.CANCELLED):
        return 2
    if payment.status == Payment.Status.OPEN and order.status == Order.Status.PENDING:
        return 3
    return 5


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    total = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    # The frozen copy from checkout, or null on orders placed before addresses existed.
    shipping_address = serializers.DictField(read_only=True)
    # Null unless the order is pending.
    pay_by = serializers.DateTimeField(read_only=True)
    # The newest checkout session's outcome, or null if payment was never started.
    payment = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "username",
            "status",
            "created_at",
            "items",
            "total",
            "shipping_address",
            "currency",
            "pay_by",
            "payment",
        ]

    def get_payment(self, order: Order) -> dict | None:
        # The payment that matters most to the shopper, ranked by payment_rank; min() keeps the first of
        # a tie, and the payments come newest first, so a tie goes to the newest. all() so the
        # prefetched payments serve it without a query.
        shown = min(order.payments.all(), key=lambda payment: payment_rank(payment, order), default=None)
        return PaymentSummarySerializer(shown).data if shown is not None else None


class OrderLineSerializer(serializers.Serializer):
    product = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=99)


class OrderCreateSerializer(serializers.Serializer):
    items = OrderLineSerializer(many=True, allow_empty=False)
    # A plain id, not a related field: place_order checks ownership and gives a missing id and
    # another user's id the same error, so the response can't tell which ids exist.
    delivery_address = serializers.IntegerField(min_value=1, required=False)
    # What the shopper was shown. place_order refuses the order if either no longer holds.
    expected_currency = serializers.ChoiceField(choices=Order.Currency.choices, required=False)
    expected_total = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
