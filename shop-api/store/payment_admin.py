"""The Payments list in /admin/: every checkout session, its refund, and the totals of the money the list holds.

Every staff user and every superuser sees it and may mark payments refunded, with no model permission to grant
(store.refund_action.is_payments_staff). Payments themselves are read-only: only store.payments writes them.
"""
import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponseBase
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.formats import date_format, number_format
from django.utils.functional import Promise
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.timezone import localtime
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from .gateway import owes_own_refund, second_payment_ids
from .models import Order, Payment
from .payment_report import payment_totals, uncounted_payments
from .refund_action import is_payments_staff, mark_refunded_action

# A whole search term such as "12" or "#12" names an order. Eighteen digits keep it inside a 64-bit integer.
ORDER_NUMBER = re.compile(r"#?(\d{1,18})")

# The query parameters the list's own filters and date drill-down send.
LIST_LOOKUPS = frozenset(
    {
        "provider__exact",
        "status__exact",
        "method__exact",
        "mode__exact",
        "paid_at__gte",
        "paid_at__lt",
        "paid_at__isnull",
        "paid_at__year",
        "paid_at__month",
        "paid_at__day",
        "refund",
        "order_state",
    }
)


def admin_datetime(value: datetime) -> str:
    """The time as the admin shows its own date-time columns, in the site's time zone."""
    return date_format(localtime(value), "DATETIME_FORMAT")


def with_currency(amount: Decimal, currency: str) -> str:
    """An amount with the code of the currency it is stored in, such as 1,250.00 SGD."""
    return f"{number_format(amount, 2, force_grouping=True)} {currency}"


def received_money(payment: Payment) -> str:
    """What the provider says a paid payment took. Empty for one not paid, and for PayMongo's, which don't say."""
    if payment.received_amount is not None:
        return with_currency(payment.received_amount, payment.received_currency)
    return gettext("Not reported") if payment.money_differs else ""


class RefundFilter(admin.SimpleListFilter):
    """Payments waiting for a refund, and payments staff have marked refunded."""

    title = _("refund")
    parameter_name = "refund"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> Sequence[tuple[str, str | Promise]]:
        return [("awaiting", _("Awaiting refund")), ("refunded", _("Refunded"))]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Payment]) -> QuerySet[Payment]:
        if self.value() == "awaiting":
            return queryset.filter(needs_refund=True)
        if self.value() == "refunded":
            return queryset.filter(refunded_at__isnull=False)
        return queryset


class PaidButPendingFilter(admin.SimpleListFilter):
    """Unrefunded paid payments whose order is still pending: the money is in, but the order wasn't marked paid."""

    title = _("order")
    parameter_name = "order_state"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> Sequence[tuple[str, str | Promise]]:
        return [("paid_pending", _("Pending, already paid"))]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Payment]) -> QuerySet[Payment]:
        if self.value() == "paid_pending":
            return queryset.filter(
                status=Payment.Status.PAID, refunded_at__isnull=True, order__status=Order.Status.PENDING
            )
        return queryset


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """Every checkout session, newest first, with totals above the list.

    Change permission exists only for the "Mark selected payments as refunded" action: no payment can be edited,
    added or deleted here.
    """

    list_display = [
        "started",
        "order_link",
        "shopper",
        "amount_with_currency",
        "mode",
        "method",
        "status",
        "paid_at",
        "provider_payment_id",
        "refund",
    ]
    list_display_links = ["started"]
    list_select_related = ["order__user"]
    list_filter = [
        "provider",
        "status",
        "method",
        "mode",
        ("paid_at", admin.DateFieldListFilter),
        RefundFilter,
        PaidButPendingFilter,
    ]
    date_hierarchy = "paid_at"
    search_fields = ["provider_payment_id", "session_id"]
    search_help_text = _(
        "Search by order number (12 or #12), provider reference (PayMongo's start with pay_) or checkout session "
        "(PayMongo's start with cs_)."
    )
    actions = [mark_refunded_action]
    # checkout_url is left out: an open session's URL lets whoever has it pay on the shopper's behalf.
    fieldsets = [
        (
            None,
            {"fields": ["order", "mode", "status", "amount", "currency", "method", "provider_payment_id", "paid_at"]},
        ),
        (_("Refund"), {"fields": ["needs_refund", "refunded_at"]}),
        (_("Checkout session"), {"fields": ["provider", "session_id", "started"]}),
    ]

    def get_fieldsets(self, request: HttpRequest, obj: Payment | None = None) -> list:
        fieldsets = super().get_fieldsets(request, obj)
        # PayMongo's client doesn't report what a payment took.
        if obj is None or obj.provider == Payment.Provider.PAYMONGO:
            return fieldsets
        (name, options), *others = fieldsets
        fields = list(options["fields"])
        fields.insert(fields.index("currency") + 1, "received")
        return [(name, options | {"fields": fields}), *others]

    def has_module_permission(self, request: HttpRequest) -> bool:
        # Lists Payments on the admin index for staff who hold no permission in the store app.
        return is_payments_staff(request.user)

    def has_view_permission(self, request: HttpRequest, obj: Payment | None = None) -> bool:
        return is_payments_staff(request.user)

    def has_change_permission(self, request: HttpRequest, obj: Payment | None = None) -> bool:
        # Asked without a payment only to offer and run the action. Asked for one, it keeps the payment page read-only.
        return obj is None and is_payments_staff(request.user)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Payment | None = None) -> bool:
        return False

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        # Django allows any lookup on the model's own fields. Every staff user reaches this list, and could then guess
        # the checkout_url kept off the page (checkout_url__startswith), or tie up the server with a costly __regex.
        return lookup in LIST_LOOKUPS

    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        # The index and sidebar link to the list as "View", since no payment can be changed.
        return super().get_model_perms(request) | {"change": False}

    def changelist_view(self, request: HttpRequest, extra_context: dict | None = None) -> HttpResponseBase:
        """The list, titled for viewing, with the totals of every payment it matches on all its pages."""
        title = {"title": gettext("Select %s to view") % self.opts.verbose_name}
        response = super().changelist_view(request, title | (extra_context or {}))
        # Not on the action's confirmation page, which has no list, nor on a redirect.
        if isinstance(response, TemplateResponse) and "cl" in response.context_data:
            # The filtered and searched payments, before pagination.
            response.context_data["payment_totals"] = payment_totals(response.context_data["cl"].queryset)
            response.context_data["uncounted_payments"] = uncounted_payments(response.context_data["cl"].queryset)
        return response

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[Payment], search_term: str
    ) -> tuple[QuerySet[Payment], bool]:
        """A whole term such as 12 or #12 finds that order's payments only. Any other searches the provider's ids.

        The ids are random and full of digits, so searching them for 12 too would list unrelated payments.
        """
        number = ORDER_NUMBER.fullmatch(search_term.strip())
        if number:
            return queryset.filter(order_id=int(number[1])), False
        return super().get_search_results(request, queryset, search_term)

    @admin.display(description=_("Started"), ordering="created_at")
    def started(self, payment: Payment) -> str:
        return admin_datetime(payment.created_at)

    @admin.display(description=_("Order"), ordering="order__id")
    def order_link(self, payment: Payment) -> SafeString:
        url = reverse("admin:store_order_change", args=[payment.order_id], current_app=self.admin_site.name)
        return format_html('<a href="{}">Order #{}</a>', url, payment.order_id)

    @admin.display(description=_("Shopper"), ordering="order__user__username")
    def shopper(self, payment: Payment) -> str:
        return payment.order.user.username

    @admin.display(description=_("Amount"), ordering="amount")
    def amount_with_currency(self, payment: Payment) -> str:
        asked = with_currency(payment.amount, payment.currency)
        if not payment.money_differs:
            return asked
        return format_html("{}<br>{}", asked, gettext("Received: %(money)s") % {"money": received_money(payment)})

    @admin.display(description=_("Received"))
    def received(self, payment: Payment) -> str:
        return received_money(payment)

    @admin.display(description=_("Refund"), ordering="refunded_at")
    def refund(self, payment: Payment) -> str:
        # Empty for a payment owing no refund, which the admin shows as its empty-value dash. The second payment comes
        # first, since it flags a refunded payment again.
        second = second_payment_ids(payment, payment.flagged_for.split())
        if payment.needs_refund and payment.status == Payment.Status.PAID and second:
            ids = {"ids": ", ".join(sorted(second))}
            if owes_own_refund(payment):
                # Staff may have refunded the second one already, which nothing records, so they are asked to check.
                return gettext("Awaiting refund (this payment; check second payment too: %(ids)s)") % ids
            return gettext("Awaiting refund (second payment: %(ids)s)") % ids
        if payment.refunded_at is not None:
            return gettext("Refunded %(date)s") % {"date": admin_datetime(payment.refunded_at)}
        if payment.needs_refund:
            return gettext("Awaiting refund")
        return ""
