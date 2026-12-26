"""What cancelling an order in /admin/ does to its payments, and what it tells staff.

No provider is asked: the cancel goes through whatever state its payments are in, so staff finish the job in the
provider's dashboard.
"""
from .gateway import ORDER_CANCELLED
from .models import Order, Payment
from .payments import holds_paid_payment
from .services import holds_open_hitpay_request


def flag_money(order: Order) -> list[str]:
    """Flag the money held by an order staff are cancelling, and return the warnings to show them.

    `order` still has the status it is leaving. The caller holds its lock.
    """
    warnings = []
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
    elif order.status != Order.Status.PENDING:
        warnings += flag_accepted_money(order)
    if holds_open_hitpay_request(order.pk):
        warnings.append(
            f"Order #{order.pk} still has an open HitPay payment request, so the shopper may still be able to pay it. "
            "Find the request in HitPay's dashboard by the session id shown under the order's payments, and close it "
            "there if you can. If it is paid anyway, refund it from HitPay's dashboard, then mark it refunded in "
            "Payments."
        )
    return warnings


def flag_accepted_money(order: Order) -> list[str]:
    """Flag the unconfirmed payment behind an order staff marked paid by hand, now that they are cancelling it.

    They cleared its flag, which may have been because its money had arrived. Nothing else records that. A refunded
    payment says nothing about it, so only one still holding its money is taken for what paid the order.
    """
    if holds_paid_payment(order.pk):
        return []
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
