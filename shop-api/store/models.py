from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django_countries.fields import CountryField


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name


class Product(models.Model):
    category = models.ForeignKey(
        Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="products"
    )
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Price (PHP)",
    )
    # Set by staff, never converted from the PHP price.
    price_sgd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Price (SGD)",
        help_text="Leave blank if this product isn't sold in Singapore.",
    )
    stock = models.PositiveIntegerField(default=0)
    image_url = models.URLField(blank=True)
    is_active = models.BooleanField(default=True, help_text="Inactive products are hidden from customers.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.name


class DeliveryAddress(models.Model):
    class Label(models.TextChoices):
        HOME = "home", "Home"
        OFFICE = "office", "Office"
        OTHER = "other", "Other"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="delivery_addresses"
    )
    label = models.CharField(max_length=10, choices=Label.choices, default=Label.HOME)
    custom_label = models.CharField(max_length=50, blank=True, help_text="Only used when the label is Other.")
    # Set through store.addresses, which keeps each user to at most one default.
    is_default = models.BooleanField(default=False)
    recipient_name = models.CharField(max_length=100)
    phone = models.CharField(
        max_length=20,
        validators=[
            RegexValidator(
                r"^\+?[0-9][0-9 ()\-]{5,19}\Z",
                message="Enter a valid phone number, for example +63 912 345 6789.",
            )
        ],
    )
    line1 = models.CharField(max_length=200)
    line2 = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100)
    region = models.CharField(max_length=100, blank=True)
    postcode = models.CharField(max_length=20, blank=True)
    country = CountryField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "-updated_at"]
        verbose_name_plural = "delivery addresses"
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=Q(is_default=True), name="store_one_default_address_per_user"
            ),
            models.CheckConstraint(
                condition=Q(label="other") | Q(custom_label=""),
                name="store_address_custom_label_only_for_other",
            ),
            # The values of Label, which a nested Meta can't refer to.
            models.CheckConstraint(
                condition=Q(label__in=["home", "office", "other"]), name="store_address_label_in_choices"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.label_display}: {self.recipient_name}, {self.city}"

    @property
    def label_display(self) -> str:
        return resolve_label(self.label, self.custom_label)

    def snapshot_fields(self) -> dict[str, str]:
        """The Order.shipping_* values that freeze this address onto an order."""
        return {
            "shipping_label": self.label,
            "shipping_custom_label": self.custom_label,
            "shipping_recipient_name": self.recipient_name,
            "shipping_phone": self.phone,
            "shipping_line1": self.line1,
            "shipping_line2": self.line2,
            "shipping_city": self.city,
            "shipping_region": self.region,
            "shipping_postcode": self.postcode,
            "shipping_country": self.country.code,
            "shipping_country_name": self.country.name,
        }


def resolve_label(label: str, custom_label: str) -> str:
    """The name shown for an address: an Other's own name if it has one, else the choice's name."""
    if label == DeliveryAddress.Label.OTHER and custom_label:
        return custom_label
    # An unknown code shows as stored rather than raising, so one bad row can't break every
    # serialization of the orders it was copied onto.
    return dict(DeliveryAddress.Label.choices).get(label, label)


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        SHIPPED = "shipped", "Shipped"
        CANCELLED = "cancelled", "Cancelled"

    class StockState(models.TextChoices):
        HELD = "held", "Held"
        RETURNED = "returned", "Returned"
        SHIPPED = "shipped", "Shipped"

    class Currency(models.TextChoices):
        PHP = "PHP", "PHP"
        SGD = "SGD", "SGD"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="orders")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # Where the order's stock is. The status can't say: staff can set a shipped or cancelled order back to paid.
    # Written only by store.services.move_stock.
    stock_state = models.CharField(
        max_length=10, choices=StockState.choices, default=StockState.HELD, editable=False
    )
    # The currency of every OrderItem.unit_price and of the total. Set when the order is placed, and never changed.
    currency = models.CharField(
        max_length=3, choices=Currency.choices, default=Currency.PHP, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # The delivery address is copied at checkout, like OrderItem.unit_price, so editing or deleting
    # the saved address doesn't rewrite past orders. Blank on orders placed before addresses existed.
    shipping_label = models.CharField(max_length=10, blank=True, default="")
    shipping_custom_label = models.CharField(max_length=50, blank=True, default="")
    shipping_recipient_name = models.CharField(max_length=100, blank=True, default="")
    shipping_phone = models.CharField(max_length=20, blank=True, default="")
    shipping_line1 = models.CharField(max_length=200, blank=True, default="")
    shipping_line2 = models.CharField(max_length=200, blank=True, default="")
    shipping_city = models.CharField(max_length=100, blank=True, default="")
    shipping_region = models.CharField(max_length=100, blank=True, default="")
    shipping_postcode = models.CharField(max_length=20, blank=True, default="")
    shipping_country = models.CharField(max_length=2, blank=True, default="")
    # Frozen too, so a renamed country in a later django-countries release can't change a past order.
    shipping_country_name = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Order #{self.pk} ({self.get_status_display()})"

    @property
    def shipping_address(self) -> dict[str, str] | None:
        """The frozen address in a saved address's shape, or None for an order without one."""
        if self.shipping_line1 == "":
            return None
        return {
            "label": self.shipping_label,
            "custom_label": self.shipping_custom_label,
            "label_display": resolve_label(self.shipping_label, self.shipping_custom_label),
            "recipient_name": self.shipping_recipient_name,
            "phone": self.shipping_phone,
            "line1": self.shipping_line1,
            "line2": self.shipping_line2,
            "city": self.shipping_city,
            "region": self.shipping_region,
            "postcode": self.shipping_postcode,
            "country": self.shipping_country,
            "country_display": self.shipping_country_name,
        }

    @property
    def total(self) -> Decimal:
        return sum((item.subtotal for item in self.items.all()), Decimal("0.00"))

    @property
    def pay_by(self) -> datetime | None:
        """When a pending order is cancelled for want of payment, or None once it isn't pending."""
        if self.status != self.Status.PENDING:
            return None
        return self.created_at + timedelta(hours=settings.UNPAID_ORDER_HOURS)


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="order_items")
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    # Price is copied at checkout, in the order's currency, so later price edits don't rewrite past orders.
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self) -> str:
        return f"{self.quantity} × {self.product}"

    @property
    def subtotal(self) -> Decimal:
        return self.unit_price * self.quantity


class Payment(models.Model):
    """One checkout session at the payment provider, made to pay one order.

    The order's own status stays what shipping goes by. store.payments sets it to paid, and only
    after asking the provider with the secret key.
    """

    class Provider(models.TextChoices):
        PAYMONGO = "paymongo", "PayMongo"
        HITPAY = "hitpay", "HitPay"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        EXPIRED = "expired", "Expired"

    class Method(models.TextChoices):
        CARD = "card", "Card"
        GCASH = "gcash", "GCash"
        PAYMAYA = "paymaya", "Maya"
        # HitPay's own name for it. Unverified: that the shop's HitPay account can offer it, and that HitPay reports
        # a paid one by this name.
        PAYNOW = "paynow_online", "PayNow"

    class Mode(models.TextChoices):
        TEST = "test", "Test"
        LIVE = "live", "Live"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    provider = models.CharField(max_length=20, choices=Provider.choices, default=Provider.PAYMONGO)
    # The secret key's mode when the session was made. A test-mode payment took no real money.
    mode = models.CharField(max_length=4, choices=Mode.choices)
    session_id = models.CharField(max_length=100, unique=True)
    # Kept so a session that is still open can be offered again rather than replaced.
    checkout_url = models.URLField(max_length=500)
    # The order's total when the session was made, in `currency`.
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    method = models.CharField(max_length=20, choices=Method.choices, blank=True)
    provider_payment_id = models.CharField(max_length=100, blank=True, verbose_name="Provider reference")
    # Waiting for a refund: money arrived for an order that was no longer pending, or that already held an
    # unrefunded paid payment, or wasn't the amount asked for. Staff refund it from the provider's dashboard, and
    # recording the refund clears it. Set on an open or expired payment, it means money may have arrived on it that
    # the provider couldn't confirm: staff look it up there, then refund it and record that, or clear the flag on the
    # order's page if no refund is due. Then only something new sets it again: see flagged_for.
    needs_refund = models.BooleanField(default=False)
    # What needs_refund has been set for on an unconfirmed payment, or for a second payment on a paid one, space-separated: the provider's ids of payments that
    # took money, or one of store.gateway's own words, which also say when a paid payment's own money is due back. Kept once staff clear the flag, so the same thing never sets it again and
    # anything new does.
    flagged_for = models.TextField(blank=True, default="", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    # The money the provider says it took, which is `amount` in `currency` unless something went wrong. Blank until
    # paid, when the provider's answer had no readable amount, and always for PayMongo, whose client doesn't report it.
    received_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    received_currency = models.CharField(max_length=3, blank=True, default="")
    # Set when staff record that they refunded the whole payment in the provider's dashboard. A refunded
    # payment keeps status paid, which is what the provider still reports about its session. One that was only flagged
    # becomes paid then, with no paid_at.
    refunded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_provider_display()} {self.session_id} ({self.get_status_display()})"

    @property
    def cleared_by_staff(self) -> bool:
        """Whether this unconfirmed payment was flagged for staff and they cleared the flag, so it is dealt with."""
        return self.status != self.Status.PAID and self.flagged_for != "" and not self.needs_refund

    @property
    def money_differs(self) -> bool:
        """Whether a paid payment took other money than it asked for, or its provider didn't say what it took."""
        return (
            self.status == self.Status.PAID
            and self.provider != self.Provider.PAYMONGO
            and (self.received_amount, self.received_currency) != (self.amount, self.currency)
        )
