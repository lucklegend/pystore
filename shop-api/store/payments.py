"""Paying for orders: starting a checkout session, confirming it, and the race with cancelling.

The gateway is always passed in. get_gateway() is the one place it is built from settings: views call
it for the provider of the order's currency and hand the result down, and tests hand down a fake.

Nothing the browser sends, and nothing in a webhook's payload, decides that an order is paid. Only
what the gateway answers when asked with the secret key does.

HitPay forgets a request once it is deleted, so it can't be asked about money that arrives on one. What can't be
settled by asking is flagged with needs_refund for staff, and until they clear it the order can't be paid or
cancelled by its shopper or the expiry job. Nor can it be cancelled while HitPay reports a payment in progress.
"""
import logging
from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal

import requests
from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import transaction
from django.db.models import Case, Q, QuerySet, Value, When
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from .currency import SYMBOLS
from .gateway import (
    GATEWAY_FAILED,
    UNKNOWN_TO_PROVIDER,
    Gateway,
    PaymentNeedsStaff,
    PaymentUnavailable,
    PaymentUnknown,
    end_session,
    flag_for_staff,
    flag_own_refund,
    names_new_money,
    retrieve,
    second_payment_ids,
)
from .hitpay import HitPayClient
from .hitpay import MINIMUM_AMOUNT as HITPAY_MINIMUM_AMOUNT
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
# How many of an order's requests a shopper's check asks HitPay about. HitPay limits the shop's calls as a whole, so
# without this one shopper with many requests could use them up. The expiry job asks about every one, and the webhook
# reports money on any. PayMongo's sessions are all checked.
SHOPPER_CHECK_LIMITS = {Payment.Provider.HITPAY: 2}
# How many requests an order may have before Pay now makes no more, as the expiry job asks HitPay about every one.
# Presses sent together can pass it by one batch, which the pay throttle bounds. PayMongo has no limit.
ORDER_REQUEST_LIMITS = {Payment.Provider.HITPAY: 10}
TOO_MANY_REQUESTS = (
    "This order can't be paid online any more, because too many payment requests were made for it. "
    "Cancel it, then order the items again."
)
PAST_PAY_BY = "This order is past its time to pay."
LIVE_IN_TEST_MODE = "This order has a live-mode payment, which can't be checked or closed in test mode."


class PaymentInProgress(ValidationError):
    """HitPay reports a payment in progress, so the order is neither cancelled nor given another request."""

    def __init__(self) -> None:
        super().__init__({"detail": "A payment for this order is still going through. Try again in a few minutes."})


def below_minimum(minimum: Decimal, currency: Order.Currency) -> str:
    return f"Orders under {SYMBOLS[currency]}{minimum:,.2f} can't be paid online."


BELOW_MINIMUM = below_minimum(MINIMUM_AMOUNT, Order.Currency.PHP)

# An order's currency never changes, so neither does the provider that charges it.
PROVIDERS = {Order.Currency.PHP: Payment.Provider.PAYMONGO, Order.Currency.SGD: Payment.Provider.HITPAY}
MINIMUM_AMOUNTS = {Order.Currency.PHP: MINIMUM_AMOUNT, Order.Currency.SGD: HITPAY_MINIMUM_AMOUNT}


def provider_for(currency: str) -> Payment.Provider:
    return PROVIDERS[Order.Currency(currency)]


def payments_enabled(currency: Order.Currency) -> bool:
    """Whether orders in this currency can be paid online, which its provider's keys turn on.

    The order endpoint and the payment-terms endpoint both read it here, so an order is only placed in SGD
    while the terms say SGD is on.
    """
    return provider_enabled(provider_for(currency))


def provider_enabled(provider: Payment.Provider) -> bool:
    if provider == Payment.Provider.HITPAY:
        # Without the salt no webhook can be checked, and only a webhook tells of money on a deleted request.
        return bool(settings.HITPAY_API_KEY and settings.HITPAY_SALT)
    return bool(settings.PAYMONGO_SECRET_KEY)


def minimum_order_total(currency: Order.Currency) -> Decimal | None:
    """The smallest order total that can be placed in this currency, or None when there is no minimum.

    F2: the minimum exists only because the provider can't charge less, so it applies only while payment is on.
    The order endpoint and the payment-terms endpoint both read it here.
    """
    return MINIMUM_AMOUNTS[currency] if payments_enabled(currency) else None


def get_gateway(provider: Payment.Provider, *, budget: float | None = TIMEOUT_SECONDS) -> Gateway | None:
    """The provider's client for the configured key, or None when that provider is off.

    Build one per request: `budget` is the time all of its calls share, counted from now. With None,
    each call gets TIMEOUT_SECONDS.
    """
    if not provider_enabled(provider):
        return None
    if provider == Payment.Provider.HITPAY:
        return HitPayClient(settings.HITPAY_API_KEY, settings.HITPAY_API_URL, requests.Session(), budget=budget)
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
    if holds_paid_payment(order.pk) or holds_unsettled_money(order.pk):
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
    currency = Order.Currency(order.currency)
    minimum = MINIMUM_AMOUNTS[currency]
    if total < minimum:
        raise ValidationError({"detail": below_minimum(minimum, currency)})
    if live_out_of_reach(order, gateway):
        # The key can't see whether the live session was paid, so no second one is made beside it.
        raise ValidationError({"detail": LIVE_IN_TEST_MODE})

    # Oldest first, as a shopper's check asks about the oldest.
    for payment in reachable_open_sessions(order, gateway).order_by("created_at", "pk"):
        state = retrieve(payment, gateway)
        if state.status == "open":
            # Even with a payment in progress: it is the same page, so nothing new can be paid beside it.
            return state.checkout_url
        if state.in_progress:
            raise PaymentInProgress()
        if state.status == "failed":
            # Its page may take another try, so no second session is made until it is closed.
            state = close_session(payment, gateway)
            if state is None or state.status not in ("expired", "paid"):
                raise PaymentUnavailable(GATEWAY_FAILED)
        else:
            record_session(payment, state, gateway)
        if state.status == "paid":
            raise ValidationError({"detail": NOT_PENDING})

    request_limit = ORDER_REQUEST_LIMITS.get(gateway.provider)
    if request_limit is not None:
        made = order.payments.filter(provider=gateway.provider, mode=gateway_mode(gateway))
        if made.count() >= request_limit:
            raise ValidationError({"detail": TOO_MANY_REQUESTS})

    # Built from settings, never from the request, so a caller can't send the shopper elsewhere.
    return_url = f"{settings.STOREFRONT_URL}/shop/orders/{order.pk}/payment/"
    checkout = Checkout(
        reference=str(order.pk),
        description=f"Order #{order.pk}",
        currency=order.currency,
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
        already_paid = holds_paid_payment(current.pk) or holds_unsettled_money(current.pk)
        # Made by another press since the loop above looked, seconds ago, so it is still open: no need to ask.
        # The oldest is the winner every press converges on; a newer one may be a loser being closed right now.
        made_meanwhile = reachable_open_sessions(current, gateway).order_by("created_at", "pk").first()
        # Recorded even if it is to be closed, so a payment on it is found and flagged if closing fails.
        payment = Payment.objects.create(
            order=current,
            provider=gateway.provider,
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


def check_payment(order: Order, gateway: Gateway | None, *, limit: int | None = None) -> bool:
    """Ask the gateway about the order's unpaid sessions and record its answers. Safe to repeat.

    `limit` is the most sessions to ask about, or None for every one: see sessions_to_check for which come first.

    Sessions already recorded expired are asked about too, so money taken on one anyway is recorded
    (and flagged for refund if the order has moved on) rather than dropped. A key can't see the other
    mode's sessions, so only the key's own mode is asked about. Under a live key, test sessions are
    passed by. Under a test key, a live session raises PaymentUnavailable once the rest are recorded,
    so nothing goes on to cancel an order that may hold real money. So does a session only staff can settle,
    unless the order turns out paid. A pending order's open session that its provider doesn't know is flagged.
    Returns True if a payment is still in progress on any of them.
    """
    unpaid = order.payments.exclude(status=Payment.Status.PAID)
    if gateway is None:
        if unpaid.filter(status=Payment.Status.OPEN).exists():
            raise PaymentUnavailable()
        return False
    unsettled = None
    unknown = []
    in_progress = False
    for payment in sessions_to_check(
        unpaid.filter(provider=gateway.provider, mode=gateway_mode(gateway)), limit
    ):
        try:
            state = retrieve(payment, gateway)
        except PaymentNeedsStaff as error:
            # No later check will get past it, so the rest are asked about now.
            unsettled = error
            if isinstance(error, PaymentUnknown):
                unknown.append(payment.pk)
            continue
        except PaymentUnavailable:
            if Order.objects.filter(pk=order.pk, status=Order.Status.PAID).exists():
                # The shopper's payment is recorded. Money on a session left unasked is still
                # reported by the webhook, which takes expired sessions too.
                logger.info("Order %s is paid; stopped checking its other sessions", order.pk)
                return False
            raise
        record_session(payment, state, gateway)
        in_progress = in_progress or state.in_progress
    if live_out_of_reach(order, gateway):
        raise PaymentUnavailable(LIVE_IN_TEST_MODE)
    # Asked again, since another request may have closed one while the rest were asked about.
    for payment in Payment.objects.filter(
        pk__in=unknown, status=Payment.Status.OPEN, order__status=Order.Status.PENDING
    ):
        flag_for_staff(payment, "its provider doesn't know it", frozenset({UNKNOWN_TO_PROVIDER}))
    if unsettled is not None and not Order.objects.filter(pk=order.pk, status=Order.Status.PAID).exists():
        raise unsettled
    return in_progress


def sessions_to_check(payments: QuerySet[Payment], limit: int | None = None) -> list[Payment]:
    """Open sessions first, oldest first, then the expired ones, of which a limit keeps the newest.

    After a double press the oldest open session is the one every press was given, so the one most
    likely paid is asked about before the time budget goes on sessions that were closed.
    """
    still_open = Case(When(status=Payment.Status.OPEN, then=Value(0)), default=Value(1))
    ordered = list(payments.order_by(still_open, "created_at", "pk"))
    if limit is None or len(ordered) <= limit:
        return ordered
    unended = [payment for payment in ordered if payment.status == Payment.Status.OPEN][:limit]
    ended = [payment for payment in ordered if payment.status != Payment.Status.OPEN]
    room = limit - len(unended)
    return unended + (ended[-room:] if room else [])


def confirm_session(session_id: str, gateway: Gateway) -> None:
    """Check the session a webhook named, whether open or recorded expired.

    One that isn't ours, or is already recorded paid, is ignored.
    """
    payment = unpaid_payment(session_id, gateway)
    if payment is not None:
        record_session(payment, retrieve(payment, gateway), gateway)


def unpaid_payment(session_id: str, gateway: Gateway) -> Payment | None:
    return (
        Payment.objects.filter(provider=gateway.provider, session_id=session_id)
        .exclude(status=Payment.Status.PAID)
        .first()
    )


def close_open_sessions(order: Order, gateway: Gateway | None) -> bool:
    """Expire the order's open sessions at the gateway, so nothing more can be paid on them.

    Returns True if one turned out to be paid already, which records the payment. With no gateway,
    or for a session the gateway can't be asked about (including once the gateway's budget is spent),
    nothing is closed: if it is paid later, mark_paid flags the money for a refund. Under a test key,
    an unpaid live session (open or recorded expired) is refused with a ValidationError before anything
    is closed, as check_payment refuses it, since a payment on it would reach nothing that flags it.
    A session only staff can settle raises PaymentNeedsStaff once the rest are closed, so its order isn't cancelled.
    Nor is one with a payment in progress: that session is left open, and raises PaymentInProgress.
    """
    if gateway is None:
        return False
    if live_out_of_reach(order, gateway):
        raise ValidationError({"detail": LIVE_IN_TEST_MODE})
    just_paid = False
    in_progress = False
    unsettled = None
    for payment in reachable_open_sessions(order, gateway):
        try:
            state = end_session(payment, gateway)
        except PaymentNeedsStaff as error:
            unsettled = error
        except PaymentUnavailable:
            continue
        else:
            record_session(payment, state, gateway)
            just_paid = just_paid or state.status == "paid"
            in_progress = in_progress or state.in_progress
    if just_paid:
        return True
    if unsettled is not None:
        raise unsettled
    if in_progress:
        raise PaymentInProgress()
    return False


def close_session(payment: Payment, gateway: Gateway) -> SessionState | None:
    """Expire one session and record how it ended, or return None if the gateway couldn't say."""
    try:
        state = end_session(payment, gateway)
    except PaymentUnavailable:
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
        order.payments.filter(
            provider=gateway.provider, status=Payment.Status.OPEN, mode=Payment.Mode.TEST
        ).update(status=Payment.Status.EXPIRED)
    return order.payments.filter(
        provider=gateway.provider, status=Payment.Status.OPEN, mode=gateway_mode(gateway)
    )


def live_out_of_reach(order: Order, gateway: Gateway) -> bool:
    """True if the key is a test one and the order has an unpaid (open or expired) live session.

    A test key can neither see nor expire a live session, so check, cancel and the expiry job all
    refuse such an order. Only this direction matters. A live key can pass test sessions by, since
    they hold no money.
    """
    return (
        gateway_mode(gateway) == Payment.Mode.TEST
        and order.payments.exclude(status=Payment.Status.PAID)
        .filter(provider=gateway.provider, mode=Payment.Mode.LIVE)
        .exists()
    )


def holds_paid_payment(order_id: int | None) -> bool:
    """Whether the order holds an unrefunded paid payment, so cancelling it or putting it back to pending would
    reverse a sale.

    A refunded payment no longer counts: its money has gone back to the shopper. None, for an order not
    saved yet, holds nothing.
    """
    return Payment.objects.filter(order_id=order_id, status=Payment.Status.PAID, refunded_at__isnull=True).exists()


def holds_unsettled_money(order_id: int) -> bool:
    """Whether the order has a payment flagged for staff that was never confirmed paid.

    Money may have been taken on it, so the order is neither charged again nor cancelled until staff clear the flag.
    """
    return Payment.objects.filter(order_id=order_id, needs_refund=True).exclude(status=Payment.Status.PAID).exists()


def record_session(payment: Payment, state: SessionState, gateway: Gateway) -> None:
    """Store what the gateway said about a session. An open session changes nothing, nor does a failed one.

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
    So does money that isn't what this payment asked for. The order's status is then left alone. A payment still
    flagged for a second payment stays flagged, though it pays the order.
    Locks the order, then the payment, so a webhook and a return check landing together record it once.
    Returns True if this call marked the order paid.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        current = Payment.objects.select_for_update().get(pk=payment.pk)
        if current.status == Payment.Status.PAID:
            return False
        # Read before the status changes: only an unconfirmed payment is ever cleared. Staff were asked only about the
        # payments it was flagged for, so any other is new money.
        cleared = current.cleared_by_staff and state.payment_id in current.flagged_for.split()
        current.status = Payment.Status.PAID
        current.method = state.method
        current.provider_payment_id = state.payment_id
        current.paid_at = timezone.now()
        current.received_amount = state.amount
        current.received_currency = state.currency
        money_matches = is_money_asked_for(current, state)
        # Read before current.save(), so only the order's other payments count.
        sole_payment = money_matches and not holds_paid_payment(order.pk)
        order_paid = sole_payment and order.status == Order.Status.PENDING
        # Staff cleared its flag and marked the order paid by hand, so this is the money they accepted.
        accepted = sole_payment and cleared and order.status in (Order.Status.PAID, Order.Status.SHIPPED)
        if order_paid:
            order.status = Order.Status.PAID
            order.save(update_fields=["status"])
        # A flag set while this payment was unconfirmed is cleared, unless it also names another payment.
        second_payment = current.needs_refund and bool(second_payment_ids(current, current.flagged_for.split()))
        current.needs_refund = second_payment
        if not (order_paid or accepted):
            flag_own_refund(current)
        current.save()
    if not money_matches:
        logger.error(
            "Payment %s of order %s took %s %s for reference %r, not the %s %s it asked for. The order isn't paid.",
            current.pk,
            order.pk,
            state.amount,
            state.currency,
            state.reference,
            current.amount,
            current.currency,
        )
    return order_paid


def is_money_asked_for(payment: Payment, state: SessionState) -> bool:
    """Whether a paid session took this payment's amount, in its currency, for its order.

    PayMongo is exempt: its client doesn't report the money, and its sessions are made with the order's own lines.
    From any other provider, a value left out is a mismatch.
    """
    if payment.provider == Payment.Provider.PAYMONGO:
        return True
    return (state.amount, state.currency, state.reference) == (
        payment.amount,
        payment.currency,
        str(payment.order_id),
    )


def mark_refunded(
    payment_ids: Iterable[int], *, shown: Mapping[int, str] | None = None, now: datetime | None = None
) -> list[Payment]:
    """Record that staff refunded these payments in full from the provider's dashboard, and clear needs_refund.

    Only payments not yet refunded that are paid, or flagged as holding money the provider couldn't confirm, are
    marked. The rest are skipped, and one already refunded keeps its first refunded_at. The gateway isn't asked:
    PayMongo still reports a refunded session paid. A flagged payment becomes paid, since money that was refunded had
    been taken, with no paid_at, as the shop never learned it. A repeated webhook then can't flag it again.
    `shown` is each payment's flagged_for as staff saw it when they confirmed. One flagged for other money since is
    skipped, as nobody has refunded that. Without `shown`, none is.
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
        markable = (
            Payment.objects.select_for_update()
            .filter(Q(status=Payment.Status.PAID) | Q(needs_refund=True), pk__in=ids, refunded_at__isnull=True)
            .order_by("pk")
        )
        marked = [
            payment.pk
            for payment in markable
            if shown is None or not names_new_money(payment, shown.get(payment.pk, ""))
        ]
        Payment.objects.filter(pk__in=marked).update(
            status=Payment.Status.PAID, refunded_at=refunded_at, needs_refund=False
        )
    return list(Payment.objects.select_related("order").filter(pk__in=marked))
