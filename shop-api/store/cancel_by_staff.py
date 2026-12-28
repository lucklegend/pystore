"""What cancelling an order in /admin/ does to its payments, and what it tells staff.

No provider is asked: the cancel goes through whatever state its payments are in, so staff finish the job in the
provider's dashboard.
"""
from .gateway import ORDER_CANCELLED, second_payment_ids
from .models import Order, Payment
from .services import holds_open_hitpay_request


def flag_money(order: Order) -> list[str]:
    """Flag the money held by an order staff are cancelling, and return the warnings to show them.

    `order` still has the status it is leaving. The caller holds its lock.
    """
    warnings = second_payment_warnings(order)
    # A payment marked refunded in Payments has had its money returned already.
    unflagged = Payment.objects.filter(
        order_id=order.pk, status=Payment.Status.PAID, needs_refund=False, refunded_at__isnull=True
    )
    # The order's currency fixes its provider, so any of them names the dashboard.
    paid = unflagged.first()
    if paid is not None:
        unflagged.update(needs_refund=True)
        warnings.append(
            f"Order #{order.pk} has a paid payment, now marked as needing a refund. "
            f"Refund it from {paid.get_provider_display()}'s dashboard, then mark it refunded in Payments."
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


def second_payment_warnings(order: Order) -> list[str]:
    """Say that a payment already flagged for a second one is now due back as well.

    Its flag is set already, so nothing else tells staff that cancelling makes the order's own payment a refund too.
    """
    flagged = Payment.objects.filter(
        order_id=order.pk, status=Payment.Status.PAID, needs_refund=True, refunded_at__isnull=True
    )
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
