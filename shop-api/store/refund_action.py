"""The Payments list's "Mark selected payments as refunded" action, and who may use it.

Staff refund a payment from its provider's dashboard, then record it here. The shop sends no refunds.
"""
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.views.main import PAGE_VAR
from django.contrib.auth.models import AbstractUser, AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _

from .gateway import names_new_money, reported_payment_ids
from .models import Order, Payment
from .payments import holds_paid_payment, mark_refunded


# Before a payment's id, the confirmation page's field for what the payment was flagged for when it was shown.
FLAGGED_FOR_SHOWN = "flagged_for_shown_"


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
        record_refunds(modeladmin, request)
        return None
    markable = []
    skipped = []
    for payment in queryset.select_related("order"):
        holds_money = payment.status == Payment.Status.PAID or payment.needs_refund
        if holds_money and payment.refunded_at is None:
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
    providers = {payment.get_provider_display() for payment in markable}
    context = {
        **modeladmin.admin_site.each_context(request),
        "title": ngettext("Mark %(count)d payment as refunded", "Mark %(count)d payments as refunded", count)
        % {"count": count},
        "subtitle": None,
        "opts": modeladmin.opts,
        "markable": markable,
        # Marking one of these records every payment on it as refunded, so staff see them all by name.
        "several": [
            {"payment": payment, "ids": ", ".join(sorted(ids))}
            for payment in markable
            if len(ids := reported_payment_ids(payment)) > 1
        ],
        "flagged_for_shown": FLAGGED_FOR_SHOWN,
        # Empty when the payments are with both providers, and each row then names its own.
        "sole_provider": providers.pop() if len(providers) == 1 else "",
        "skipped": skipped,
        "action_checkbox_name": ACTION_CHECKBOX_NAME,
        "confirm_url": first_page_url(request),
        "media": modeladmin.media,
    }
    request.current_app = modeladmin.admin_site.name
    return TemplateResponse(request, "admin/store/payment/mark_refunded_confirmation.html", context)


def first_page_url(request: HttpRequest) -> str:
    """The list as staff had it, filters and all, without its page number.

    Django builds the list before it runs an action, and gives up with no message if the page is gone. Payments
    marked refunded leave a filtered list, so the last page can go while staff confirm, or because they did.
    """
    params = request.GET.copy()
    params.pop(PAGE_VAR, None)
    return f"{request.path}?{params.urlencode()}" if params else request.path


def record_refunds(modeladmin: admin.ModelAdmin, request: HttpRequest) -> None:
    """Mark the confirmed payments refunded, log each, and tell staff what happened.

    Only the payments the confirmation page posted are marked: those staff saw listed. mark_refunded marks
    whatever is paid or flagged when it takes the lock, so a payment paid after the page loaded must never reach it. The
    action's own queryset isn't used: it is the whole filtered list when select_across is posted, and it loses a
    confirmed payment that stopped matching the list's filters while the page was open. mark_refunded checks each
    payment again under lock, so one refunded since the page loaded is skipped, and so is one flagged for more money.
    """
    posted = set(request.POST.getlist(ACTION_CHECKBOX_NAME))
    # A refund is never recorded without its history entry: it can't be undone here, and the entry is its record.
    with transaction.atomic():
        confirmed = modeladmin.get_queryset(request).filter(pk__in=posted)
        # Missing from a page rendered before this was posted, which then reads as showing no flag.
        shown = {pk: request.POST.get(f"{FLAGGED_FOR_SHOWN}{pk}", "") for pk in confirmed.values_list("pk", flat=True)}
        marked = mark_refunded(shown, shown=shown)
        more_money = [
            payment
            for payment in confirmed.filter(refunded_at__isnull=True)
            if names_new_money(payment, shown.get(payment.pk, ""))
        ]
        for payment in marked:
            # Only a payment the provider never confirmed has no paid time.
            unconfirmed = " It hadn't been confirmed as paid." if payment.paid_at is None else ""
            modeladmin.log_change(request, payment, f"Marked as refunded.{unconfirmed}")
    if marked:
        modeladmin.message_user(
            request,
            ngettext("%(count)d payment marked as refunded.", "%(count)d payments marked as refunded.", len(marked))
            % {"count": len(marked)},
            messages.SUCCESS,
        )
    for payment in more_money:
        modeladmin.message_user(
            request,
            gettext(
                "The payment of order #%(order)d wasn't marked as refunded: %(provider)s reported more money on it "
                "while the page was open. Look it up in %(provider)s's dashboard, then try again."
            )
            % {"order": payment.order_id, "provider": payment.get_provider_display()},
            messages.WARNING,
        )
    # Counted from what the page posted, so every payment staff confirmed is accounted for.
    skipped = len(posted - {str(payment.pk) for payment in [*marked, *more_money]})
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
