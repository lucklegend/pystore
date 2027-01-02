"""What cancelling an order in /admin/ does to its payments, and what it tells staff.

No provider is asked: the cancel goes through whatever state its payments are in, so staff finish the job in the
provider's dashboard.
"""
from .gateway import ORDER_CANCELLED, flag_own_refund, owes_own_refund, second_payment_ids
from .models import Order, Payment
from .services import holds_open_hitpay_request


def flag_money(order: Order) -> list[str]:
    """Flag the money held by an order staff are cancelling, and return the warnings to show them.

    `order` still has the status it is leaving. The caller holds its lock.
    """
    # A payment marked refunded in Payments has had its money returned already.
    paid = list(
        Payment.objects.select_for_update().filter(
            order_id=order.pk, status=Payment.Status.PAID, refunded_at__isnull=True
        )
    )
    unflagged = [payment for payment in paid if not payment.needs_refund]
    warnings = second_payment_warnings(order, [payment for payment in paid if payment.needs_refund])
    for payment in paid:
        # One flagged only for a second payment now owes its own money too. Recording that also keeps the flag when an
        # order page opened before this cancel, or the save that makes it, unticks the box.
        if not owes_own_refund(payment):
            flag_own_refund(payment)
            payment.save(update_fields=["flagged_for", "needs_refund"])
    if unflagged:
        # The order's currency fixes its provider, so any of them names the dashboard.
        warnings.append(
            f"Order #{order.pk} has a paid payment, now marked as needing a refund. "
            f"Refund it from {unflagged[0].get_provider_display()}'s dashboard, then mark it refunded in Payments."
        )
    if order.status != Order.Status.PENDING:
        warnings += flag_accepted_money(order)
    if holds_open_hitpay_request(order.pk):
        warnings.append(
            f"Order #{order.pk} still has an open HitPay payment request, so the shopper may still be able to pay it. "
            "Find the request in HitPay's dashboard by the session id shown under the order's payments, and close it "
            "there if you can. If it is paid anyway, refund it from HitPay's dashboard, then mark it refunded in "
            "Payments."
        )
    return warnings


def second_payment_warnings(order: Order, flagged: list[Payment]) -> list[str]:
    """Say that a payment already flagged for a second one is now due back as well."""
    return [
        f"Order #{order.pk} has a payment that was already marked as needing a refund, for a second payment on the same "
        f"request. Now that the order is cancelled, refund both from {payment.get_provider_display()}'s dashboard, "
        "then mark the payment refunded in Payments."
        for payment in flagged
        if second_payment_ids(payment, payment.flagged_for.split())
    ]


def flag_accepted_money(order: Order) -> list[str]:
    """Flag the unconfirmed payments whose flag staff had cleared, now that they are cancelling the order.

    They may have cleared it because the money had arrived. Nothing else records that, so it holds whatever else is on
    the order: another paid payment doesn't mean this one took nothing.
    """
    payments = Payment.objects.select_for_update().filter(order_id=order.pk)
    cleared = [payment for payment in payments if payment.cleared_by_staff]
    if not cleared:
        return []
    for payment in cleared:
        # Named, so saving an order page left open since the flag was last set doesn't clear it.
        payment.flagged_for = " ".join(sorted({*payment.flagged_for.split(), ORDER_CANCELLED}))
        payment.needs_refund = True
        payment.save(update_fields=["flagged_for", "needs_refund"])
    return [
        f"Order #{order.pk} has a payment that staff checked but that was never confirmed. The payment is now marked "
        f"as needing a refund. Look it up in {cleared[0].get_provider_display()}'s dashboard. If it took money, "
        "refund it there, then mark it refunded in Payments. If it didn't, untick Needs refund."
    ]
