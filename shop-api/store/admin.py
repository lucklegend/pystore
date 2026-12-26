from collections.abc import Sequence

from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.db.models import Q, QuerySet
from django.forms.formsets import BaseFormSet
from django.http import HttpRequest
from django.utils import translation
from django.utils.functional import Promise
from django.utils.html import format_html_join
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext_lazy as _

# Registers PaymentAdmin. Django's autodiscovery imports only this module.
from . import payment_admin  # noqa: F401
from .cancel_by_staff import flag_money
from .models import Category, DeliveryAddress, Order, OrderItem, Payment, Product
from .payment_admin import received_money, with_currency
from .payments import holds_paid_payment
from .refund_action import is_payments_staff
from .services import StockShort, move_stock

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


class NoSgdPriceFilter(admin.SimpleListFilter):
    """Products with no SGD price, which aren't sold in Singapore."""

    title = _("SGD price")
    parameter_name = "sgd_price"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> Sequence[tuple[str, str | Promise]]:
        return [("none", _("No SGD price"))]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Product]) -> QuerySet[Product]:
        if self.value() == "none":
            return queryset.filter(price_sgd__isnull=True)
        return queryset


class ProductListForm(forms.ModelForm):
    """Each changelist row's fields. The list gives them no label, and its two price boxes sit side by side."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        for name in ("price", "price_sgd"):
            field = self.fields[name]
            field.widget.attrs["aria-label"] = f"{field.label} for {self.instance.name}"


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "price", "price_sgd", "stock", "is_active", "updated_at"]
    list_filter = ["is_active", "category", NoSgdPriceFilter]
    list_editable = ["price", "price_sgd", "stock", "is_active"]
    search_fields = ["name", "description"]

    def get_changelist_form(self, request: HttpRequest, **kwargs) -> type[forms.ModelForm]:
        return super().get_changelist_form(request, form=ProductListForm, **kwargs)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    fields = ["product", "quantity", "unit_price_with_currency"]
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[OrderItem]:
        # Each unit price is shown in its order's currency.
        return super().get_queryset(request).select_related("order")

    @admin.display(description=_("Unit price"))
    def unit_price_with_currency(self, item: OrderItem) -> str | None:
        # The inline's blank row has no price.
        if item.unit_price is None:
            return None
        return with_currency(item.unit_price, item.order.currency)


class PaymentInlineForm(forms.ModelForm):
    """Lets staff clear needs_refund when no refund is due, and never set it.

    A refund made in the provider's dashboard is recorded from Payments instead, which clears the flag as well.

    Decided from the value the page was rendered with, which the page posts back beside the box, so a
    flag that a late payment set while the page was open is never cleared by a Save that didn't show it. Nor is
    one set again for something new, or on a payment confirmed as paid since: the page posts back what the payment
    was flagged for and its status, too.
    """

    # What the payment was flagged for, and its status, when the page was rendered. Never saved.
    flagged_for_shown = forms.CharField(widget=forms.HiddenInput, required=False)
    status_shown = forms.CharField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = Payment
        fields = ("needs_refund",)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["needs_refund"]
        field.show_hidden_initial = True
        self.fields["flagged_for_shown"].initial = self.instance.flagged_for
        self.fields["status_shown"].initial = self.instance.status
        # Read before validation copies the posted value onto the instance.
        self.flagged_now = self.instance.needs_refund
        if self.is_bound:
            # Missing from a page rendered before this field was posted, and from one rendered unticked,
            # whose hidden copy is drawn disabled along with the box. Both read as rendered unticked.
            rendered = self.data.get(self.add_initial_prefix("needs_refund"))
            self.rendered_ticked = rendered == "True"
            self.rendered_flagged_for = self.data.get(self.add_prefix("flagged_for_shown"), "")
            # A page rendered before this field was posted could only show the flag on a paid payment.
            self.rendered_paid = self.data.get(self.add_prefix("status_shown"), "paid") == Payment.Status.PAID
        else:
            self.rendered_ticked = self.instance.needs_refund
            self.rendered_flagged_for = self.instance.flagged_for
            self.rendered_paid = self.instance.status == Payment.Status.PAID
        # A disabled field ignores what is posted, so staff can clear the flag but never set it.
        field.disabled = not self.rendered_ticked

    def has_changed(self) -> bool:
        """True only when saving clears the flag: rendered ticked, posted unticked, and still set as it was shown.

        So the formset doesn't save a payment it would only overwrite, and the admin log records no change
        that wasn't made.
        """
        return (
            self.rendered_ticked
            and not self["needs_refund"].data
            and self.flagged_now
            and self.rendered_flagged_for == self.instance.flagged_for
            and self.rendered_paid == (self.instance.status == Payment.Status.PAID)
        )

    def save(self, commit: bool = True) -> Payment:
        # Writes the flag alone, and only if it is still set. The instance was loaded before any payment that
        # lands meanwhile, so saving it would write its stale fields back. There is nothing to defer for
        # commit=False.
        if self.has_changed():
            paid = Q(status=Payment.Status.PAID)
            Payment.objects.filter(
                paid if self.rendered_paid else ~paid,
                pk=self.instance.pk,
                needs_refund=True,
                flagged_for=self.rendered_flagged_for,
            ).update(needs_refund=False)
        return self.instance


class PaymentInline(admin.TabularInline):
    """The order's checkout sessions, as the provider reported them.

    Changed only by store.payments, except that staff clear needs_refund when no refund is due. Every staff
    user sees it and may do that, as on the Payments list.
    """

    model = Payment
    form = PaymentInlineForm
    extra = 0
    can_delete = False
    fields = [
        "provider",
        "session_id",
        "mode",
        "status",
        "method",
        "amount",
        "currency",
        "provider_payment_id",
        "needs_refund",
        "refunded_at",
        "created_at",
        "paid_at",
    ]
    readonly_fields = [name for name in fields if name != "needs_refund"] + ["received"]

    def get_fields(self, request: HttpRequest, obj: Order | None = None) -> list[str]:
        fields = [*self.fields, "flagged_for_shown", "status_shown"]
        # PayMongo's client doesn't report what a payment took, so PHP orders have nothing to show here.
        if obj is not None and obj.currency == Order.Currency.SGD:
            fields.insert(fields.index("currency") + 1, "received")
        return fields

    @admin.display(description=_("Received"))
    def received(self, payment: Payment) -> str:
        return received_money(payment)

    def has_add_permission(self, request: HttpRequest, obj: Order | None = None) -> bool:
        return False

    def has_view_permission(self, request: HttpRequest, obj: Order | None = None) -> bool:
        return is_payments_staff(request.user)

    def has_change_permission(self, request: HttpRequest, obj: Order | None = None) -> bool:
        return is_payments_staff(request.user)


class NeedsRefundFilter(admin.SimpleListFilter):
    """Orders holding money that came in after they stopped being pending, or that staff cancelled once paid.

    Refund these from the provider's dashboard, then mark the payment refunded in Payments, which clears the flag.
    Unticking Needs refund on the order instead says that no refund is due.
    """

    title = _("needs refund")
    parameter_name = "needs_refund"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> Sequence[tuple[str, str | Promise]]:
        return [("yes", _("Yes"))]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Order]) -> QuerySet[Order]:
        if self.value() == "yes":
            return queryset.filter(payments__needs_refund=True).distinct()
        return queryset


class PaymentModeFilter(admin.SimpleListFilter):
    """Orders with a payment in the given mode. One paid in test mode took no money, so don't ship it."""

    title = _("payment mode")
    parameter_name = "payment_mode"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> Sequence[tuple[str, str | Promise]]:
        return Payment.Mode.choices

    def queryset(self, request: HttpRequest, queryset: QuerySet[Order]) -> QuerySet[Order]:
        if self.value() in Payment.Mode.values:
            return queryset.filter(payments__mode=self.value()).distinct()
        return queryset


def refused_status_orders(request: HttpRequest) -> set[int]:
    """The orders whose posted status OrderAdmin.save_model refused in this request."""
    return getattr(request, "refused_status_orders", set())


# Pending puts an order back on sale to its shopper and the expiry job, which neither a cancelled nor a shipped one is.
NEVER_BACK_TO_PENDING = frozenset({Order.Status.CANCELLED, Order.Status.SHIPPED})


class OrderStatusForm(forms.ModelForm):
    """The order's change form, and each changelist row's. It writes the status only if staff changed it.

    The page posts the status it was rendered with beside the field. A status that store.payments changed
    while the page was open is then kept, not overwritten by the value the page still showed.
    """

    class Meta:
        model = Order
        fields = ("status",)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Absent for staff who may only view orders.
        if "status" in self.fields:
            self.fields["status"].show_hidden_initial = True

    def clean_status(self) -> str:
        if "status" not in self.changed_data:
            return self.instance.status
        status = self.cleaned_data["status"]
        if status == Order.Status.PENDING and self.instance.status in NEVER_BACK_TO_PENDING:
            raise forms.ValidationError(
                f"A {self.instance.get_status_display().lower()} order can't go back to pending."
            )
        # Pending hands the order to the expiry job and to Pay now again, with the money already taken.
        # An order marked paid by hand, with no payment, can still go back.
        if status == Order.Status.PENDING and holds_paid_payment(self.instance.pk):
            raise forms.ValidationError("This order has a paid payment, so it can't go back to pending.")
        return status


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    form = OrderStatusForm
    list_display = ["id", "user", "ordered_items", "order_total", "currency", "status", "payment_mode", "created_at"]
    list_filter = ["status", "currency", PaymentModeFilter, NeedsRefundFilter]
    list_editable = ["status"]
    inlines = [OrderItemInline, PaymentInline]
    fieldsets = [
        (None, {"fields": ["user", "status"]}),
        (_("Shipping address"), {"fields": SHIPPING_FIELDS}),
    ]
    # The address is a copy taken at checkout, and stays as it was. The currency was set then too.
    readonly_fields = [*SHIPPING_FIELDS, "currency", "order_total"]

    def get_fieldsets(self, request: HttpRequest, obj: Order | None = None) -> list:
        fieldsets = super().get_fieldsets(request, obj)
        # An order being added has no total to show.
        if obj is None:
            return fieldsets
        (name, options), *others = fieldsets
        return [(name, options | {"fields": [*options["fields"], "currency", "order_total"]}), *others]

    def get_changelist_form(self, request: HttpRequest, **kwargs) -> type[forms.ModelForm]:
        # The default builds a plain ModelForm, not self.form.
        return super().get_changelist_form(request, form=self.form, **kwargs)

    def save_model(self, request: HttpRequest, obj: Order, form: forms.ModelForm, change: bool) -> None:
        """Save the order, with its status checked again under the order's lock.

        A payment can land after the form was validated: on the changelist, every row is validated before the
        transaction begins. A status staff didn't change keeps the one in the database. A changed one is refused
        if the order's status moved since the page was rendered, and pending is still refused for an order that is
        cancelled, shipped or has a paid payment. Cancelling flags the order's unrefunded paid payments for a refund,
        and leaving cancelled with a payment still flagged warns staff. So does cancelling with a HitPay request open.
        The order's stock moves with its status.
        """
        if not change:
            super().save_model(request, obj, form, change)
            return
        # None from a page served before the rendered status was posted. Its save gets every check but that one.
        rendered = form.data.get(form.add_initial_prefix("status"))
        with transaction.atomic():
            current = Order.objects.select_for_update().get(pk=obj.pk)
            # Saving writes every field, and this one may have changed since the order was loaded.
            obj.stock_state = current.stock_state
            if "status" not in form.changed_data:
                obj.status = current.status
            elif rendered is not None and rendered != current.status:
                # A payment or a cancel landed since: saving would overwrite it, or re-flag a cleared refund.
                self.refuse_status(
                    request,
                    obj,
                    current,
                    f"Order #{obj.pk} changed while you were editing it, so its status wasn't saved. "
                    "Reload the page and try again.",
                )
            elif obj.status == Order.Status.PENDING and current.status in NEVER_BACK_TO_PENDING:
                self.refuse_status(
                    request,
                    obj,
                    current,
                    f"Order #{obj.pk} is {current.get_status_display().lower()}, so it can't go back to pending.",
                )
            elif obj.status == Order.Status.PENDING and holds_paid_payment(obj.pk):
                self.refuse_status(
                    request,
                    obj,
                    current,
                    f"Order #{obj.pk} has a paid payment, so its status was left as {current.get_status_display()}.",
                )
            elif obj.status == Order.Status.CANCELLED and current.status != Order.Status.CANCELLED:
                # Only on a real cancel.
                for warning in flag_money(current):
                    self.message_user(request, warning, messages.WARNING)
            if obj.status != current.status:
                self.move_stock_with_status(request, obj, current)
            if (
                current.status == Order.Status.CANCELLED
                and obj.status != Order.Status.CANCELLED
                and Payment.objects.filter(order_id=obj.pk, needs_refund=True).exists()
            ):
                self.message_user(
                    request,
                    f"Order #{obj.pk} still has a payment marked as needing a refund. "
                    "Untick it if no refund is due.",
                    messages.WARNING,
                )
            super().save_model(request, obj, form, change)

    def move_stock_with_status(self, request: HttpRequest, order: Order, current: Order) -> None:
        """Return or take the stock the order's new status calls for, or refuse the status if there isn't enough."""
        try:
            move_stock(order, order.status)
        except StockShort as error:
            self.refuse_status(
                request,
                order,
                current,
                f"Order #{order.pk} was left as {current.get_status_display()}, because its stock was returned and "
                f"there isn't enough now. {' '.join(error.short)}",
            )
            return
        if order.status == Order.Status.CANCELLED and order.stock_state == Order.StockState.SHIPPED:
            self.message_user(
                request,
                f"Order #{order.pk} was shipped, so its stock wasn't returned. "
                "If the goods are back, add them to the stock in Products.",
                messages.WARNING,
            )

    def refuse_status(self, request: HttpRequest, order: Order, current: Order, reason: str) -> None:
        """Keep the order's status as it is in the database, and tell staff why.

        The order is noted on the request, so construct_change_message and message_user don't claim the status
        changed.
        """
        order.status = current.status
        request.refused_status_orders = {*refused_status_orders(request), order.pk}
        self.message_user(request, reason, messages.ERROR)

    def construct_change_message(
        self, request: HttpRequest, form: forms.ModelForm, formsets: list[BaseFormSet] | None, add: bool = False
    ) -> list[dict]:
        """Django's history entry for the save, without a status change save_model refused.

        Called on the change page and for each changelist row. Whatever else the save changed stays in.
        """
        message = super().construct_change_message(request, form, formsets, add)
        if form.instance.pk not in refused_status_orders(request):
            return message
        # The status was changed on the form, so the order's own entry is there, first, naming the fields it
        # changed by their untranslated labels. The inlines' entries follow it.
        own, *inlines = message
        with translation.override(None):
            status = str(form.fields["status"].label)
        kept = [label for label in own["changed"]["fields"] if label != status]
        return ([{"changed": {"fields": kept}}] if kept else []) + inlines

    def message_user(
        self,
        request: HttpRequest,
        message: str,
        level: int | str = messages.INFO,
        extra_tags: str = "",
        fail_silently: bool = False,
    ) -> None:
        # Django's "was changed successfully", on either page, would contradict the refusal shown beside it. The
        # changelist's count would include the refused rows, so it goes too: the rows saved show their new status.
        if level == messages.SUCCESS and refused_status_orders(request):
            return
        super().message_user(request, message, level, extra_tags, fail_silently)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Order]:
        # One query for every listed order's items, and one for their payments, rather than one per row.
        return super().get_queryset(request).select_related("user").prefetch_related("items__product", "payments")

    @admin.display(description=_("Items"))
    def ordered_items(self, order: Order) -> SafeString:
        return format_html_join(
            mark_safe("<br>"), "{} × {}", ((item.quantity, item.product.name) for item in order.items.all())
        )

    @admin.display(description=_("Total"))
    def order_total(self, order: Order) -> str:
        return with_currency(order.total, order.currency)

    @admin.display(description=_("Payment mode"))
    def payment_mode(self, order: Order) -> str:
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
