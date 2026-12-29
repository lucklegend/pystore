"""Asking a payment provider about one checkout session, or to end it, and what the shop makes of its answers.

An answer that can't be had now is PaymentUnavailable. One that never will be is PaymentNeedsStaff, and the order is
left as it was either way. store.payments records the answers these functions return.
"""
import logging
from collections.abc import Iterable
from typing import Protocol

from django.db import transaction
from rest_framework.exceptions import APIException

from .hitpay import UNLISTED
from .models import Payment
from .paymongo import Checkout, GatewayError, NoAnswer, SessionGone, SessionState, SessionUnclear

logger = logging.getLogger(__name__)

GATEWAY_FAILED = "The payment service didn't respond."
# In Payment.flagged_for, a payment flagged because its provider doesn't know it.
UNKNOWN_TO_PROVIDER = "unknown"
# In Payment.flagged_for, a payment staff had cleared, flagged again because they cancelled its order.
ORDER_CANCELLED = "cancelled"
# In Payment.flagged_for, a payment recorded paid whose own money is due back, not only a second payment's beside it.
PAYMENT_DUE = "due"
# The words that say why money is due back, rather than name money.
REASONS = frozenset({ORDER_CANCELLED, PAYMENT_DUE})
# What Payment.flagged_for can hold beside the provider's payment ids.
NOT_PAYMENT_IDS = REASONS | {UNKNOWN_TO_PROVIDER, UNLISTED}


class Gateway(Protocol):
    # A Payment.Provider value.
    provider: str
    # True for live keys, False for test ones.
    live: bool

    def create_session(self, checkout: Checkout) -> SessionState: ...

    def retrieve_session(self, session_id: str) -> SessionState: ...

    def expire_session(self, session_id: str) -> SessionState: ...


class PaymentUnavailable(APIException):
    """Payment is off (no secret key), or the gateway failed. Either way the order stays as it was."""

    status_code = 503
    default_detail = "Payments aren't set up."
    default_code = "payment_unavailable"


class PaymentNeedsStaff(PaymentUnavailable):
    """One of the order's payments can't be settled by asking the gateway, now or later, so staff must look at it."""

    default_detail = "This order's payment needs to be checked by our staff."


class PaymentUnknown(PaymentNeedsStaff):
    """The provider doesn't have an open payment's session.

    Not flagged where it is raised: another request may have just deleted the session, and be about to record that.
    store.payments.check_payment flags one that is still open.
    """


def retrieve(payment: Payment, gateway: Gateway) -> SessionState:
    """Ask the gateway about a session. Raises PaymentUnavailable, or PaymentNeedsStaff if asking again won't help."""
    try:
        return gateway.retrieve_session(payment.session_id)
    except SessionGone as error:
        return gone_state(payment, error)
    except SessionUnclear as error:
        return unclear_state(payment, error)
    except GatewayError as error:
        logger.warning("Couldn't retrieve checkout session %s: %s", payment.session_id, error)
        raise PaymentUnavailable(GATEWAY_FAILED) from error


def gone_state(payment: Payment, error: SessionGone) -> SessionState:
    """What a session the gateway doesn't have counts as: expired if it is recorded so, since this shop deleted it.

    So does one staff have dealt with. Any other open one wasn't deleted here. The key may now be another account's,
    and the session may have been paid, so it raises PaymentUnknown. Read from the database, as another request may
    have just closed it.
    """
    stored = Payment.objects.get(pk=payment.pk)
    if stored.status == Payment.Status.EXPIRED or stored.cleared_by_staff:
        return expired_state(payment)
    logger.error("Open payment %s of order %s is unknown to its provider: %s", payment.pk, payment.order_id, error)
    raise PaymentUnknown() from error


def expired_state(payment: Payment) -> SessionState:
    return SessionState(payment.session_id, payment.checkout_url, "expired", method="", payment_id="")


def unclear_state(payment: Payment, error: SessionUnclear) -> SessionState:
    """Flag a session that holds money for staff, or say what it counts as if they have dealt with that money."""
    if flag_for_staff(payment, str(error), error.payment_ids):
        raise PaymentNeedsStaff() from error
    return error.state


def flag_for_staff(payment: Payment, reason: str, evidence: frozenset[str]) -> bool:
    """Set needs_refund on a payment that isn't recorded paid but may hold money. True if it now waits for staff.

    `evidence` names what was found. Only something the payment wasn't flagged for before sets the flag, and is
    logged, so staff who have cleared it aren't asked about the same thing twice, and new money is never missed.
    """
    with transaction.atomic():
        current = Payment.objects.select_for_update().get(pk=payment.pk)
        if current.status == Payment.Status.PAID:
            return False
        known = frozenset(current.flagged_for.split())
        if evidence <= known:
            return current.needs_refund
        current.flagged_for = " ".join(sorted(known | evidence))
        current.needs_refund = True
        current.save(update_fields=["flagged_for", "needs_refund"])
    logger.error("Payment %s of order %s needs staff: %s", payment.pk, payment.order_id, reason)
    return True


def second_payment_ids(payment: Payment, ids: Iterable[str]) -> frozenset[str]:
    """Which of these name a payment other than the one recorded on `payment`."""
    return frozenset(ids) - NOT_PAYMENT_IDS - {payment.provider_payment_id}


def reported_payment_ids(payment: Payment) -> frozenset[str]:
    """Every payment the provider has named on this one's session, the recorded one included."""
    return (frozenset(payment.flagged_for.split()) | {payment.provider_payment_id}) - NOT_PAYMENT_IDS - {""}


def owes_own_refund(payment: Payment) -> bool:
    """Whether a payment recorded paid is flagged for its own money, whatever else it is flagged for.

    With no second payment named, its own money is the only thing the flag can be for.
    """
    if payment.status != Payment.Status.PAID or not payment.needs_refund or payment.refunded_at is not None:
        return False
    words = payment.flagged_for.split()
    return PAYMENT_DUE in words or not second_payment_ids(payment, words)


def flag_own_refund(payment: Payment) -> None:
    """Set the flag on a payment recorded paid for its own money. The caller holds its lock, and saves it."""
    payment.flagged_for = " ".join(sorted({*payment.flagged_for.split(), PAYMENT_DUE}))
    payment.needs_refund = True


def names_new_money(payment: Payment, shown: str) -> bool:
    """Whether the payment is now flagged for money it wasn't when `shown` was its flagged_for."""
    return bool(set(payment.flagged_for.split()) - set(shown.split()) - REASONS)


def flag_second_payment(payment: Payment, ids: frozenset[str]) -> None:
    """Flag a payment recorded paid, refunded or not, if `ids` name money taken beside it.

    Does nothing to a payment not recorded paid, which is flag_for_staff's. An id is only ever flagged once, so staff
    who have cleared the flag aren't asked about the same money again. Whether the payment's own money is due back as
    well is kept in flagged_for, since the one flag now stands for both.
    """
    with transaction.atomic():
        current = Payment.objects.select_for_update().get(pk=payment.pk)
        if current.status != Payment.Status.PAID:
            return
        known = frozenset(current.flagged_for.split())
        new = second_payment_ids(current, ids) - known
        if not new:
            return
        # Taken out too: left from a flag staff have cleared, it would say the payment's own money is due again.
        reasons = {PAYMENT_DUE} if owes_own_refund(current) else set()
        current.flagged_for = " ".join(sorted((known - {PAYMENT_DUE}) | new | reasons))
        current.needs_refund = True
        current.save(update_fields=["flagged_for", "needs_refund"])
    logger.error(
        "Payment %s of order %s needs staff: its session took another payment, %s",
        payment.pk,
        payment.order_id,
        ", ".join(sorted(new)),
    )


def end_session(payment: Payment, gateway: Gateway) -> SessionState:
    """Expire one session at the gateway and return how it ended, which the caller records.

    One with a payment in progress is left open, and returned as such. Raises PaymentUnavailable if the gateway
    couldn't say, and PaymentNeedsStaff if it never will.
    """
    if payment.provider == Payment.Provider.HITPAY:
        # Asked first, since a deleted request can no longer say that a payment on it is in progress.
        state = retrieve(payment, gateway)
        if state.in_progress or state.status in ("expired", "paid"):
            return state
    try:
        return gateway.expire_session(payment.session_id)
    except SessionGone as error:
        return gone_state(payment, error)
    except GatewayError as refusal:
        expire_error = refusal
    # A paid session can't be expired, so the refusal may mean it was just paid: ask.
    try:
        return gateway.retrieve_session(payment.session_id)
    except SessionGone as error:
        if isinstance(expire_error, NoAnswer):
            # The session was there a moment ago, so this shop's own delete went through and only its answer was lost.
            return expired_state(payment)
        return gone_state(payment, error)
    except SessionUnclear as error:
        return unclear_state(payment, error)
    except GatewayError as error:
        logger.warning("Couldn't expire checkout session %s: %s; then %s", payment.session_id, expire_error, error)
        raise PaymentUnavailable(GATEWAY_FAILED) from error
