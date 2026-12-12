from django import forms
from django.contrib import admin
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from .models import Category, DeliveryAddress, Order, OrderItem, Payment, Product

SHIPPING_FIELDS = [
    "shipping_label",
    "shipping_custom_label",
    "shipping_recipient_name",
    "shipping_phone",
    "shipping_line1",
    "shipping_line2",
    "shipping_city",
    "shipping_region",
    "shipping_postcode",
    "shipping_country",
    "shipping_country_name",
]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    search_fields = ["name"]


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "price", "stock", "is_active", "updated_at"]
    list_filter = ["is_active", "category"]
    list_editable = ["price", "stock", "is_active"]
    search_fields = ["name", "description"]


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ["product", "quantity", "unit_price"]


class PaymentInlineForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ("needs_refund",)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # A disabled field ignores what is posted, so staff can clear the flag but never set it.
        self.fields["needs_refund"].disabled = not self.instance.needs_refund


class PaymentInline(admin.TabularInline):
    """The order's checkout sessions, as the provider reported them.

    Changed only by store.payments, except that staff clear needs_refund once they have refunded the
    payment in PayMongo's dashboard.
    """

    model = Payment
    form = PaymentInlineForm
    extra = 0
    can_delete = False
    fields = [
        "session_id",
        "mode",
        "status",
        "method",
        "amount",
        "currency",
        "provider_payment_id",
        "needs_refund",
        "created_at",
        "paid_at",
    ]
    readonly_fields = [name for name in fields if name != "needs_refund"]

    def has_add_permission(self, request, obj=None) -> bool:
        return False


class NeedsRefundFilter(admin.SimpleListFilter):
    """Orders holding money that came in after they stopped being pending. Refund these from PayMongo's dashboard."""

    title = _("needs refund")
    parameter_name = "needs_refund"

    def lookups(self, request, model_admin):
        return [("yes", _("Yes"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(payments__needs_refund=True).distinct()
        return queryset


class PaymentModeFilter(admin.SimpleListFilter):
    """Orders with a payment in the given mode. One paid in test mode took no money, so don't ship it."""

    title = _("payment mode")
    parameter_name = "payment_mode"

    def lookups(self, request, model_admin):
        return Payment.Mode.choices

    def queryset(self, request, queryset):
        if self.value() in Payment.Mode.values:
            return queryset.filter(payments__mode=self.value()).distinct()
        return queryset


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "ordered_items", "order_total", "status", "payment_mode", "created_at"]
    list_filter = ["status", PaymentModeFilter, NeedsRefundFilter]
    list_editable = ["status"]
    inlines = [OrderItemInline, PaymentInline]
    fieldsets = [
        (None, {"fields": ["user", "status"]}),
        (_("Shipping address"), {"fields": SHIPPING_FIELDS}),
    ]
    # The address is a copy taken at checkout, and stays as it was.
    readonly_fields = SHIPPING_FIELDS

    def get_queryset(self, request):
        # One query for every listed order's items, and one for their payments, rather than one per row.
        return super().get_queryset(request).select_related("user").prefetch_related("items__product", "payments")

    @admin.display(description=_("Items"))
    def ordered_items(self, order: Order):
        return format_html_join(
            mark_safe("<br>"), "{} × {}", ((item.quantity, item.product.name) for item in order.items.all())
        )

    @admin.display(description=_("Total"))
    def order_total(self, order: Order):
        return order.total

    @admin.display(description=_("Payment mode"))
    def payment_mode(self, order: Order):
        # Empty for an order with no payment, which the admin shows as its empty-value dash.
        modes = {payment.mode for payment in order.payments.all()}
        return ", ".join(str(label) for value, label in Payment.Mode.choices if value in modes)


@admin.register(DeliveryAddress)
class DeliveryAddressAdmin(admin.ModelAdmin):
    list_display = ["user", "address_label", "is_default", "recipient_name", "city", "country"]
    list_select_related = ["user"]
    search_fields = ["recipient_name", "user__username", "city"]
    # Changing the default here would skip store.addresses, which clears the user's old one.
    readonly_fields = ["is_default"]

    @admin.display(description=_("Label"))
    def address_label(self, address: DeliveryAddress):
        return address.label_display
