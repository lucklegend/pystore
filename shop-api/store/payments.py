"""Paying for orders: starting a checkout session, confirming it, and the race with cancelling.

The gateway is always passed in. get_gateway() is the one place it is built from settings: views call
it and hand the result down, and tests hand down a fake.

Nothing the browser sends, and nothing in a webhook's payload, decides that an order is paid. Only
what the gateway answers when asked with the secret key does.
"""
import logging
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Protocol

import requests
from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import transaction
from django.db.models import Case, QuerySet, Value, When
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, ValidationError

from .models import Order, Payment
from .paymongo import (
    MINIMUM_AMOUNT,
    TIMEOUT_SECONDS,
    Checkout,
    GatewayError,
    LineItem,
    PayMongoClient,
    SessionState,
)

logger = logging.getLogger(__name__)

NOT_PENDING = "Only pending orders can be paid."
ALREADY_PAID = "This order has already been paid."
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


def payments_enabled() -> bool:
    """Whether a secret key is configured, which is what turns payment on."""
    return bool(settings.PAYMONGO_SECRET_KEY)


def minimum_order_total() -> Decimal | None:
    """The smallest order total that can be placed, or None when there is no minimum.

    F2: the minimum exists only because PayMongo can't charge less, so it applies only while payment is on.
    The order endpoint and the payment-terms endpoint both read it here.
    """
    return MINIMUM_AMOUNT if payments_enabled() else None


def get_gateway(*, budget: float | None = TIMEOUT_SECONDS) -> Gateway | None:
    """The PayMongo client for the configured secret key, or None when payment is off.

    Build one per request: `budget` is the time all of its calls share, counted from now. With None,
    each call gets TIMEOUT_SECONDS.
    """
    if not payments_enabled():
        return None
    return PayMongoClient(
        settings.PAYMONGO_SECRET_KEY, settings.PAYMONGO_API_URL, requests.Session(), budget=budget
    )


def start_payment(order: Order, user: AbstractBaseUser | AnonymousUser, gateway: Gateway | None) -> str:
    """Return the checkout URL for the user's own pending order: its open session's if it has one, else a new one.

    Another user's order is a 404, for staff too: nobody pays someone else's order. A pending order that
    already holds an unrefunded paid payment (put back to pending by hand) is refused with ALREADY_PAID,
    before any gateway call, and again under the order lock once the new session is made.
    """
    if order.user_id != user.pk:
        raise NotFound()
    if order.status != Order.Status.PENDING:
        raise ValidationError({"detail": NOT_PENDING})
    if holds_paid_payment(order.pk):
        raise ValidationError({"detail": ALREADY_PAID})
    pay_by = order.pay_by
    if pay_by is not None and timezone.now() >= pay_by:
        # The expiry job is about to cancel it; a session made now would race that.
        raise ValidationError({"detail": PAST_PAY_BY})
    if gateway is None:
        raise PaymentUnavailable()
    # Checked once payment is known to be on, as minimum_order_total() has it (F2): with payment off, an order
    # under the minimum gets the same answer as any other.
    total = order.total
    if total < MINIMUM_AMOUNT:
        raise ValidationError({"detail": BELOW_MINIMUM})
    if live_out_of_reach(order, gateway):
        # The key can't see whether the live session was paid, so no second one is made beside it.
        raise ValidationError({"detail": LIVE_IN_TEST_MODE})

    for payment in reachable_open_sessions(order, gateway):
        state = retrieve(gateway, payment.session_id)
        if state.status == "open":
            return state.checkout_url
        record_session(payment, state, gateway)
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

    # Made before the lock, never under it: on SQLite the lock holds every write in the shop.
    with transaction.atomic():
        current = Order.objects.select_for_update().get(pk=order.pk)
        still_pending = current.status == Order.Status.PENDING
        already_paid = holds_paid_payment(current.pk)
        # Made by another press since the loop above looked, seconds ago, so it is still open: no need to ask.
        # The oldest is the winner every press converges on; a newer one may be a loser being closed right now.
        made_meanwhile = reachable_open_sessions(current, gateway).order_by("created_at", "pk").first()
        # Recorded even if it is to be closed, so a payment on it is found and flagged if closing fails.
        payment = Payment.objects.create(
            order=current,
            mode=gateway_mode(gateway),
            session_id=state.id,
            checkout_url=state.checkout_url,
            amount=total,
            currency=checkout.currency,
        )
    if not still_pending:
        # Cancelled or paid while the session was being made: close it so it can't take money.
        close_session(payment, gateway)
        raise ValidationError({"detail": NOT_PENDING})
    if already_paid:
        # Still pending, but a paid payment was recorded while the session was being made: close it so it
        # can't take the money a second time.
        close_session(payment, gateway)
        raise ValidationError({"detail": ALREADY_PAID})
    if made_meanwhile is not None:
        # Another press won: both shoppers get its session, and this one is closed.
        close_session(payment, gateway)
        return made_meanwhile.checkout_url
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
    for payment in sessions_to_check(unpaid.filter(mode=gateway_mode(gateway))):
        try:
            state = retrieve(gateway, payment.session_id)
        except PaymentUnavailable:
            if Order.objects.filter(pk=order.pk, status=Order.Status.PAID).exists():
                # The shopper's payment is recorded. Money on a session left unasked is still
                # reported by the webhook, which takes expired sessions too.
                logger.info("Order %s is paid; stopped checking its other sessions", order.pk)
                return
            raise
        record_session(payment, state, gateway)
    if live_out_of_reach(order, gateway):
        raise PaymentUnavailable(LIVE_IN_TEST_MODE)


def sessions_to_check(payments: QuerySet[Payment]) -> QuerySet[Payment]:
    """Open sessions first, oldest first, then the expired ones.

    After a double press the oldest open session is the one every press was given, so the one most
    likely paid is asked about before the time budget goes on sessions that were closed.
    """
    still_open = Case(When(status=Payment.Status.OPEN, then=Value(0)), default=Value(1))
    return payments.order_by(still_open, "created_at", "pk")


def confirm_session(session_id: str, gateway: Gateway) -> None:
    """Check the session a webhook named, whether open or recorded expired.

    One that isn't ours, or is already recorded paid, is ignored.
    """
    payment = Payment.objects.filter(session_id=session_id).exclude(status=Payment.Status.PAID).first()
    if payment is not None:
        record_session(payment, retrieve(gateway, payment.session_id), gateway)


def close_open_sessions(order: Order, gateway: Gateway | None) -> bool:
    """Expire the order's open sessions at the gateway, so nothing more can be paid on them.

    Returns True if one turned out to be paid already, which records the payment. With no gateway,
    or for a session the gateway can't be asked about (including once the gateway's budget is spent),
    nothing is closed: if it is paid later, mark_paid flags the money for a refund. Under a test key,
    an unpaid live session (open or recorded expired) is refused with a ValidationError before anything
    is closed, as check_payment refuses it, since a payment on it would reach nothing that flags it.
    """
    if gateway is None:
        return False
    if live_out_of_reach(order, gateway):
        raise ValidationError({"detail": LIVE_IN_TEST_MODE})
    states = [close_session(payment, gateway) for payment in reachable_open_sessions(order, gateway)]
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
    record_session(payment, state, gateway)
    return state


def gateway_mode(gateway: Gateway) -> Payment.Mode:
    return Payment.Mode.LIVE if gateway.live else Payment.Mode.TEST


def reachable_open_sessions(order: Order, gateway: Gateway) -> QuerySet[Payment]:
    """The order's open sessions in the key's mode, the only ones the key can ask about or close.

    Under a live key, the order's open test sessions are first recorded expired: they hold no money,
    and a live key can neither see nor close them. Under a test key, live sessions are left as they
    are, for live_out_of_reach to refuse.
    """
    if gateway.live:
        order.payments.filter(status=Payment.Status.OPEN, mode=Payment.Mode.TEST).update(
            status=Payment.Status.EXPIRED
        )
    return order.payments.filter(status=Payment.Status.OPEN, mode=gateway_mode(gateway))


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


def holds_paid_payment(order_id: int | None) -> bool:
    """Whether the order holds an unrefunded paid payment, so cancelling it or putting it back to pending would
    reverse a sale.

    A refunded payment no longer counts: its money has gone back to the shopper. None, for an order not
    saved yet, holds nothing.
    """
    return Payment.objects.filter(order_id=order_id, status=Payment.Status.PAID, refunded_at__isnull=True).exists()


def retrieve(gateway: Gateway, session_id: str) -> SessionState:
    try:
        return gateway.retrieve_session(session_id)
    except GatewayError as error:
        logger.warning("Couldn't retrieve checkout session %s: %s", session_id, error)
        raise PaymentUnavailable(GATEWAY_FAILED) from error


def record_session(payment: Payment, state: SessionState, gateway: Gateway) -> None:
    """Store what the gateway said about a session. An open session changes nothing.

    A payment that pays the order closes the order's other open sessions, so a second checkout page
    can't take money too. One that can't be closed stays open, and money paid on it later is flagged
    for a refund by mark_paid.
    """
    if state.status == "paid":
        if mark_paid(payment, state):
            for other in reachable_open_sessions(payment.order, gateway).exclude(pk=payment.pk):
                close_session(other, gateway)
    elif state.status == "expired":
        # Conditional, so a payment recorded as paid meanwhile is never turned back.
        Payment.objects.filter(pk=payment.pk, status=Payment.Status.OPEN).update(status=Payment.Status.EXPIRED)


def mark_paid(payment: Payment, state: SessionState) -> bool:
    """Record the payment as paid, and its order too if the order is still pending.

    Money that reaches an order no longer pending (cancelled while the PayMongo page was open, or
    already paid through another session), or still pending but already holding another unrefunded paid
    payment (staff put a paid order back to pending), stays recorded, with needs_refund set for staff to act on.
    The order's status is then left alone.
    Locks the order, then the payment, so a webhook and a return check landing together record it once.
    Returns True if this call marked the order paid.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        current = Payment.objects.select_for_update().get(pk=payment.pk)
        if current.status == Payment.Status.PAID:
            return False
        current.status = Payment.Status.PAID
        current.method = state.method
        current.provider_payment_id = state.payment_id
        current.paid_at = timezone.now()
        # Read before current.save(), so only the order's other payments count.
        order_paid = order.status == Order.Status.PENDING and not holds_paid_payment(order.pk)
        if order_paid:
            order.status = Order.Status.PAID
            order.save(update_fields=["status"])
        else:
            current.needs_refund = True
        current.save()
    return order_paid


def mark_refunded(payment_ids: Iterable[int], *, now: datetime | None = None) -> list[Payment]:
    """Record that staff refunded these payments in full from the provider's dashboard, and clear needs_refund.

    Only paid payments not yet refunded are marked. The rest are skipped, and one already refunded keeps
    its first refunded_at. The gateway isn't asked: PayMongo still reports a refunded session paid.
    Locks the orders, then the payments, the order mark_paid locks them in, so a refund and a late
    payment on the same order are recorded one after the other. Returns the payments it marked.
    """
    ids = list(payment_ids)
    refunded_at = now or timezone.now()
    with transaction.atomic():
        # Read only to take the locks. Every selected payment's order, not only the paid ones', so a
        # payment paid since the caller looked still has its order locked before it is marked.
        order_ids = Payment.objects.filter(pk__in=ids).values("order_id")
        list(Order.objects.select_for_update().filter(pk__in=order_ids).order_by("pk"))
        marked = list(
            Payment.objects.select_for_update()
            .filter(pk__in=ids, status=Payment.Status.PAID, refunded_at__isnull=True)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        Payment.objects.filter(pk__in=marked).update(refunded_at=refunded_at, needs_refund=False)
    return list(Payment.objects.select_related("order").filter(pk__in=marked))
