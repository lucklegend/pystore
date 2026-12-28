"""What HitPay's signed "completed" event does to the payment it names, beside asking HitPay about it.

PayMongo's paid event only asks, which is store.payments.confirm_session.
"""
from .gateway import (
    GATEWAY_FAILED,
    Gateway,
    PaymentNeedsStaff,
    PaymentUnavailable,
    flag_for_staff,
    flag_second_payment,
    retrieve,
)
from .hitpay import CompletedRequest
from .models import Payment
from .payments import record_session


def confirm_completed(request: CompletedRequest, gateway: Gateway) -> None:
    """Check the session that HitPay's signed "completed" event named, and flag it for staff unless it proves paid.

    The event is the last word on money paid to a deleted request, which HitPay can't be asked about. It still
    never marks an order or a payment paid. Raises PaymentUnavailable when asking again could settle it, so the
    webhook answers 503 and HitPay may send the event again. The flag is set even then, as it may not
    (Unverified), and mark_paid clears it if the payment proves good. Safe to repeat: once staff have cleared the
    flag, only an event that names other payments sets it again.

    A payment already recorded paid isn't asked about, but is flagged if the event names another payment on it.
    """
    payment = Payment.objects.filter(provider=gateway.provider, session_id=request.id).first()
    if payment is None:
        return
    try:
        if payment.status != Payment.Status.PAID:
            settle(payment, request, gateway)
    finally:
        # Also when settling failed: another request may have recorded the payment paid meanwhile.
        flag_second_payment(payment, request.payment_ids)


def settle(payment: Payment, request: CompletedRequest, gateway: Gateway) -> None:
    """Ask HitPay about a payment not recorded paid, and flag it for staff unless it proves paid."""
    try:
        state = retrieve(payment, gateway)
    except PaymentNeedsStaff:
        flag_for_staff(payment, "HitPay says it was paid, but can't confirm it", request.payment_ids)
        return
    except PaymentUnavailable:
        flag_for_staff(payment, "HitPay says it was paid, but didn't answer when asked", request.payment_ids)
        raise
    record_session(payment, state, gateway)
    if state.status != "paid":
        reason = f"HitPay says it was paid, but answers {state.status} when asked"
        if flag_for_staff(payment, reason, request.payment_ids) and state.status != "expired":
            raise PaymentUnavailable(GATEWAY_FAILED)
