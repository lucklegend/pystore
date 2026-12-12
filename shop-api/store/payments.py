"""Paying for orders: starting a checkout session, confirming it, and the race with cancelling.

The gateway is always passed in. get_gateway() is the one place it is built from settings: views call
it and hand the result down, and tests hand down a fake.

Nothing the browser sends, and nothing in a webhook's payload, decides that an order is paid. Only
what the gateway answers when asked with the secret key does.
"""
import logging
from typing import Protocol

import requests
from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, ValidationError

from .models import Order, Payment
from .paymongo import MINIMUM_AMOUNT, Checkout, GatewayError, LineItem, PayMongoClient, SessionState

logger = logging.getLogger(__name__)

NOT_PENDING = "Only pending orders can be paid."
PAST_PAY_BY = "This order is past its time to pay."
BELOW_MINIMUM = f"Orders under ₱{MINIMUM_AMOUNT:,.2f} can't be paid online."
GATEWAY_FAILED = "The payment service didn't respond."
LIVE_IN_TEST_MODE = "This order has a live-mode payment, which can't be checked or closed in test mode."


class Gateway(Protocol):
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


def get_gateway() -> Gateway | None:
    """The PayMongo client for the configured secret key, or None when payment is off."""
    if not settings.PAYMONGO_SECRET_KEY:
        return None
    return PayMongoClient(settings.PAYMONGO_SECRET_KEY, settings.PAYMONGO_API_URL, requests.Session())


def start_payment(order: Order, user: AbstractBaseUser | AnonymousUser, gateway: Gateway | None) -> str:
    """Return the checkout URL for the user's own pending order: its open session's if it has one, else a new one.

    Another user's order is a 404, for staff too: nobody pays someone else's order.
    """
    if order.user_id != user.pk:
        raise NotFound()
    if order.status != Order.Status.PENDING:
        raise ValidationError({"detail": NOT_PENDING})
    pay_by = order.pay_by
    if pay_by is not None and timezone.now() >= pay_by:
        # The expiry job is about to cancel it; a session made now would race that.
        raise ValidationError({"detail": PAST_PAY_BY})
    total = order.total
    if total < MINIMUM_AMOUNT:
        raise ValidationError({"detail": BELOW_MINIMUM})
    if gateway is None:
        raise PaymentUnavailable()

    for payment in order.payments.filter(status=Payment.Status.OPEN):
        state = retrieve(gateway, payment.session_id)
        if state.status == "open":
            return state.checkout_url
        record_session(payment, state)
        if state.status == "paid":
            raise ValidationError({"detail": NOT_PENDING})

    # Built from settings, never from the request, so a caller can't send the shopper elsewhere.
    return_url = f"{settings.STOREFRONT_URL}/shop/orders/{order.pk}/payment/"
    checkout = Checkout(
        reference=str(order.pk),
        description=f"Order #{order.pk}",
        currency=settings.SHOP_CURRENCY,
        line_items=tuple(
            LineItem(item.product.name, item.quantity, item.unit_price) for item in order.items.all()
        ),
        success_url=return_url,
        # Lets the storefront word its message; it never decides the payment status.
        cancel_url=f"{return_url}?from=cancel",
    )
    try:
        state = gateway.create_session(checkout)
    except GatewayError as error:
        logger.warning("Couldn't create a checkout session for order %s: %s", order.pk, error)
        raise PaymentUnavailable(GATEWAY_FAILED) from error

    with transaction.atomic():
        current = Order.objects.select_for_update().get(pk=order.pk)
        payment = Payment.objects.create(
            order=current,
            mode=gateway_mode(gateway),
            session_id=state.id,
            checkout_url=state.checkout_url,
            amount=total,
            currency=checkout.currency,
        )
        still_pending = current.status == Order.Status.PENDING
    if not still_pending:
        # Cancelled or paid while the session was being made: close it so it can't take money.
        close_session(payment, gateway)
        raise ValidationError({"detail": NOT_PENDING})
    return state.checkout_url


def check_payment(order: Order, gateway: Gateway | None) -> None:
    """Ask the gateway about each of the order's unpaid sessions and record its answers. Safe to repeat.

    Sessions already recorded expired are asked about too, so money taken on one anyway is recorded
    (and flagged for refund if the order has moved on) rather than dropped. A key can't see the other
    mode's sessions, so only the key's own mode is asked about. Under a live key, test sessions are
    passed by. Under a test key, a live session raises PaymentUnavailable once the rest are recorded,
    so nothing goes on to cancel an order that may hold real money.
    """
    unpaid = order.payments.exclude(status=Payment.Status.PAID)
    if gateway is None:
        if unpaid.filter(status=Payment.Status.OPEN).exists():
            raise PaymentUnavailable()
        return
    for payment in unpaid.filter(mode=gateway_mode(gateway)):
        record_session(payment, retrieve(gateway, payment.session_id))
    if live_out_of_reach(order, gateway):
        raise PaymentUnavailable(LIVE_IN_TEST_MODE)


def confirm_session(session_id: str, gateway: Gateway) -> None:
    """Check the session a webhook named, whether open or recorded expired.

    One that isn't ours, or is already recorded paid, is ignored.
    """
    payment = Payment.objects.filter(session_id=session_id).exclude(status=Payment.Status.PAID).first()
    if payment is not None:
        record_session(payment, retrieve(gateway, payment.session_id))


def close_open_sessions(order: Order, gateway: Gateway | None) -> bool:
    """Expire the order's open sessions at the gateway, so nothing more can be paid on them.

    Returns True if one turned out to be paid already, which records the payment. With no gateway,
    or for a session the gateway can't be asked about, nothing is closed: if it is paid later,
    mark_paid flags the money for a refund. Under a test key, an unpaid live session (open or recorded
    expired) is refused with a ValidationError before anything is closed, as check_payment refuses it,
    since a payment on it would reach nothing that flags it.
    """
    if gateway is None:
        return False
    if live_out_of_reach(order, gateway):
        raise ValidationError({"detail": LIVE_IN_TEST_MODE})
    states = [close_session(payment, gateway) for payment in order.payments.filter(status=Payment.Status.OPEN)]
    return any(state is not None and state.status == "paid" for state in states)


def close_session(payment: Payment, gateway: Gateway) -> SessionState | None:
    """Expire one session and record how it ended, or return None if the gateway couldn't say."""
    try:
        state = gateway.expire_session(payment.session_id)
    except GatewayError as expire_error:
        # A paid session can't be expired, so the refusal may mean it was just paid: ask.
        try:
            state = gateway.retrieve_session(payment.session_id)
        except GatewayError as error:
            logger.warning("Couldn't expire checkout session %s: %s; then %s", payment.session_id, expire_error, error)
            return None
    record_session(payment, state)
    return state


def gateway_mode(gateway: Gateway) -> Payment.Mode:
    return Payment.Mode.LIVE if gateway.live else Payment.Mode.TEST


def live_out_of_reach(order: Order, gateway: Gateway) -> bool:
    """True if the key is a test one and the order has an unpaid (open or expired) live session.

    A test key can neither see nor expire a live session, so check, cancel and the expiry job all
    refuse such an order. Only this direction matters. A live key can pass test sessions by, since
    they hold no money.
    """
    return (
        gateway_mode(gateway) == Payment.Mode.TEST
        and order.payments.exclude(status=Payment.Status.PAID).filter(mode=Payment.Mode.LIVE).exists()
    )


def retrieve(gateway: Gateway, session_id: str) -> SessionState:
    try:
        return gateway.retrieve_session(session_id)
    except GatewayError as error:
        logger.warning("Couldn't retrieve checkout session %s: %s", session_id, error)
        raise PaymentUnavailable(GATEWAY_FAILED) from error


def record_session(payment: Payment, state: SessionState) -> None:
    """Store what the gateway said about a session. An open session changes nothing."""
    if state.status == "paid":
        mark_paid(payment, state)
    elif state.status == "expired":
        # Conditional, so a payment recorded as paid meanwhile is never turned back.
        Payment.objects.filter(pk=payment.pk, status=Payment.Status.OPEN).update(status=Payment.Status.EXPIRED)


def mark_paid(payment: Payment, state: SessionState) -> None:
    """Record the payment as paid, and its order too if the order is still pending.

    Money that reaches an order no longer pending (cancelled while the PayMongo page was open, or
    already paid through another session) stays recorded, with needs_refund set for staff to act on.
    Locks the order, then the payment, so a webhook and a return check landing together record it once.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        current = Payment.objects.select_for_update().get(pk=payment.pk)
        if current.status == Payment.Status.PAID:
            return
        current.status = Payment.Status.PAID
        current.method = state.method
        current.provider_payment_id = state.payment_id
        current.paid_at = timezone.now()
        if order.status == Order.Status.PENDING:
            order.status = Order.Status.PAID
            order.save(update_fields=["status"])
        else:
            current.needs_refund = True
        current.save()
