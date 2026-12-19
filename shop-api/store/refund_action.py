"""The Payments list's "Mark selected payments as refunded" action, and who may use it.

Staff refund a payment from PayMongo's dashboard, then record it here. The shop sends no refunds.
"""
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth.models import AbstractUser, AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _

from .models import Order, Payment
from .payments import holds_paid_payment, mark_refunded


def is_payments_staff(user: AbstractUser | AnonymousUser) -> bool:
    """Who may see payments and mark them refunded: every active staff user and every active superuser.

    The user's decision for 0010. No model permission has to be granted.
    """
    return user.is_active and (user.is_staff or user.is_superuser)


@admin.action(permissions=["change"], description=_("Mark selected payments as refunded"))
def mark_refunded_action(
    modeladmin: admin.ModelAdmin, request: HttpRequest, queryset: QuerySet[Payment]
) -> TemplateResponse | None:
    """Show which of the selected payments would be marked refunded, and mark them once staff confirm.

    Django calls this for the list's POST and again for the confirmation page's, which posts post=yes. The rule
    is checked on both, beside the admin's change permission. Returning None goes back to the list.
    """
    # Registered on any other model, the selected rows' ids would be marked as payment ids.
    if queryset.model is not Payment or not is_payments_staff(request.user):
        raise PermissionDenied
    if request.POST.get("post") == "yes":
        record_refunds(modeladmin, request, queryset)
        return None
    markable = []
    skipped = []
    for payment in queryset.select_related("order"):
        if payment.status == Payment.Status.PAID and payment.refunded_at is None:
            markable.append(payment)
        else:
            skipped.append(payment)
    if not markable:
        modeladmin.message_user(
            request,
            gettext(
                "None of the selected payments can be marked as refunded. "
                "Only paid payments that aren't already refunded can be."
            ),
            messages.WARNING,
        )
        return None
    count = len(markable)
    context = {
        **modeladmin.admin_site.each_context(request),
        "title": ngettext("Mark %(count)d payment as refunded", "Mark %(count)d payments as refunded", count)
        % {"count": count},
        "subtitle": None,
        "opts": modeladmin.opts,
        "markable": markable,
        "skipped": skipped,
        "action_checkbox_name": ACTION_CHECKBOX_NAME,
        "media": modeladmin.media,
    }
    request.current_app = modeladmin.admin_site.name
    return TemplateResponse(request, "admin/store/payment/mark_refunded_confirmation.html", context)


def record_refunds(modeladmin: admin.ModelAdmin, request: HttpRequest, queryset: QuerySet[Payment]) -> None:
    """Mark the confirmed payments refunded, log each, and tell staff what happened.

    Only the payments the confirmation page posted are marked: those staff saw listed as paid. mark_refunded marks
    whatever is paid when it takes the lock, so a payment paid after the page loaded must never reach it. Django's
    queryset is the whole filtered list when select_across is posted, so it only narrows the posted ids, never adds
    to them. mark_refunded checks each payment again under lock, so one refunded since the page loaded is skipped.
    """
    posted = set(request.POST.getlist(ACTION_CHECKBOX_NAME))
    # A refund is never recorded without its history entry: it can't be undone here, and the entry is its record.
    with transaction.atomic():
        marked = mark_refunded(queryset.filter(pk__in=posted).values_list("pk", flat=True))
        for payment in marked:
            modeladmin.log_change(request, payment, "Marked as refunded.")
    if marked:
        modeladmin.message_user(
            request,
            ngettext("%(count)d payment marked as refunded.", "%(count)d payments marked as refunded.", len(marked))
            % {"count": len(marked)},
            messages.SUCCESS,
        )
    # Counted from what the page posted: a payment refunded meanwhile drops out of the queryset when the list is
    # filtered to "Awaiting refund".
    skipped = len(posted - {str(payment.pk) for payment in marked})
    if skipped:
        modeladmin.message_user(
            request,
            ngettext(
                "%(count)d payment skipped: not paid, or already refunded.",
                "%(count)d payments skipped: not paid, or already refunded.",
                skipped,
            )
            % {"count": skipped},
            messages.WARNING,
        )
    # One warning per order, however many of its payments were marked.
    orders = {payment.order_id: payment.order for payment in marked}
    for order in orders.values():
        if order.status not in (Order.Status.PAID, Order.Status.SHIPPED) or holds_paid_payment(order.pk):
            continue
        if order.status == Order.Status.PAID:
            warning = gettext(
                "Order #%(order)d is still Paid, but its payment has been refunded. Cancel it if it shouldn't ship."
            )
        else:
            warning = gettext("Order #%(order)d is still Shipped, but its payment has been refunded.")
        modeladmin.message_user(request, warning % {"order": order.pk}, messages.WARNING)
