import logging
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Case, Value, When
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from store.hitpay import LATE_PAYMENT_WINDOW
from store.models import Order, Payment
from store.pacing import PacedGateway
from store.payments import (
    PROVIDERS,
    Gateway,
    PaymentInProgress,
    PaymentNeedsStaff,
    PaymentUnavailable,
    check_payment,
    get_gateway,
    provider_for,
)
from store.services import OrderHoldsPayment, PaymentStillOpen, cancel_order

logger = logging.getLogger(__name__)

# Starts every outcome of an order the run couldn't handle.
FAILED = "error"
# Starts every outcome of an order left for a later run.
LEFT_PENDING = "left pending"
MAY_BE_PAID_LATE = f"{LEFT_PENDING}: a payment to HitPay may still be on its way."
IN_PROGRESS = f"{LEFT_PENDING}: a payment for it is still going through."
# How long past an order's time to pay HitPay may report a payment in progress before staff are told. A payment is
# expected to settle within minutes (see LATE_PAYMENT_WINDOW), so by then it was most likely abandoned. A whole day
# gives one that is held up time to land, so that a run fails only when someone has to look.
IN_PROGRESS_LIMIT = timedelta(hours=24)
STUCK_IN_PROGRESS = (
    f"{FAILED}: HitPay still reports a payment for it in progress, long after its time to pay. It wasn't cancelled. "
    "Look the payment up in HitPay's dashboard, then set the order's status in /admin/."
)
NOT_CLOSED = f"{LEFT_PENDING}: its HitPay payment request couldn't be closed."
STUCK_OPEN = (
    f"{FAILED}: its HitPay payment request still can't be closed, long after its time to pay. It wasn't cancelled. "
    "Look the request up in HitPay's dashboard, then set the order's status in /admin/."
)
STUCK_UNCHECKED = (
    "HitPay still can't be asked about its payment, long after its time to pay. It wasn't cancelled. "
    "Check shop-api's HitPay key, and look the payment up in HitPay's dashboard."
)
# Seconds between the starts of a run's calls to HitPay: 30 a minute. HitPay takes 70 payment requests a minute from the
# whole shop, and may count reads and deletes too, so this leaves more than half for shoppers.
HITPAY_CALL_INTERVAL = 2
# What a run without this provider is missing, and how to give it one.
KEYLESS = {
    Payment.Provider.PAYMONGO: "no PayMongo secret key. Set PAYMONGO_SECRET_KEY in shop-api/.env.",
    Payment.Provider.HITPAY: "no HitPay API key and salt. Set HITPAY_API_KEY and HITPAY_SALT in shop-api/.env.",
}


def expire_unpaid_orders(
    gateways: Mapping[Payment.Provider, Gateway | None], *, dry_run: bool = False, now: datetime | None = None
) -> Iterator[tuple[Order, str]]:
    """Cancel every pending order past its time to pay, and say what became of each as it happens.

    The deadline is Order.pay_by's, UNPAID_ORDER_HOURS after the order was placed, the same one past
    which start_payment refuses, so the job never cancels an order its shopper may still pay for. That
    is also why it has no --hours option: a shorter deadline would cancel orders still allowed to pay.
    `gateways` holds each provider's gateway, or None for one that is off, and each order gets its currency's.
    Orders of a provider it doesn't name are left out of the run.
    An order's unpaid sessions, open or recorded expired, are checked first: one found paid
    is marked paid, not cancelled, and one that can't be checked is left for the next run rather than
    risk cancelling money already taken. With its provider off, that leaves an order with an open session
    pending. So does a payment in progress, or one HitPay can't be asked about, either of which is reported as an error
    past IN_PROGRESS_LIMIT, and a HitPay one that may still land. cancel_order then expires the open sessions and
    returns the stock, or leaves the order pending if a HitPay request can't be closed, with the same limit. An order that fails in any
    other way is reported and passed by, so the rest still run. A dry run changes and contacts nothing.
    SGD orders come last, since the job paces its calls to HitPay and the others needn't wait for that.
    """
    now = now or timezone.now()
    cutoff = now - timedelta(hours=settings.UNPAID_ORDER_HOURS)
    currencies = [currency for currency, provider in PROVIDERS.items() if provider in gateways]
    overdue = Order.objects.filter(
        status=Order.Status.PENDING, created_at__lt=cutoff, currency__in=currencies
    ).order_by(Case(When(currency=Order.Currency.SGD, then=Value(1)), default=Value(0)), "pk")
    for order in overdue:
        if dry_run:
            yield order, "would cancel"
            continue
        try:
            yield order, expire(order, gateways[provider_for(order.currency)], now)
        except Exception as error:
            logger.exception("Couldn't expire order %s", order.pk)
            yield order, f"{FAILED}: {error!r}"


def may_be_paid_late(order: Order, now: datetime, window: timedelta = LATE_PAYMENT_WINDOW) -> bool:
    """Whether money may be on its way to one of the order's HitPay requests, `window` being how long it can take.

    A PayNow code scanned before its request is deleted may still be paid, so the job waits rather than delete it.
    A request can be paid until the order's time to pay runs out, however long ago it was made. One made later than
    that, before UNPAID_ORDER_HOURS was lowered, gets the same wait. A payment that lands after the wait is flagged
    by store.hitpay_events.confirm_completed.
    """
    requests = order.payments.filter(provider=Payment.Provider.HITPAY)
    pay_by = order.created_at + timedelta(hours=settings.UNPAID_ORDER_HOURS)
    if now < pay_by + window:
        return requests.exists()
    return requests.filter(created_at__gt=now - window).exists()


def is_stuck_at_hitpay(order: Order, now: datetime) -> bool:
    """Whether an SGD order has waited on HitPay past IN_PROGRESS_LIMIT, so staff must be told."""
    return provider_for(order.currency) == Payment.Provider.HITPAY and not may_be_paid_late(
        order, now, IN_PROGRESS_LIMIT
    )


def in_progress_outcome(order: Order, now: datetime) -> str:
    """What to say of an order with a payment in progress. It is never cancelled, however long that lasts."""
    return IN_PROGRESS if may_be_paid_late(order, now, IN_PROGRESS_LIMIT) else STUCK_IN_PROGRESS


def expire(order: Order, gateway: Gateway | None, now: datetime) -> str:
    if gateway is None and may_be_paid_late(order, now):
        # It would wait with a key too, so the missing one isn't why.
        return MAY_BE_PAID_LATE
    try:
        in_progress = check_payment(order, gateway)
    except PaymentNeedsStaff as error:
        # A failure, unlike the rest of PaymentUnavailable, which it subclasses: no later run can release the order.
        return f"{FAILED}: {error.detail} It wasn't cancelled."
    except PaymentUnavailable as error:
        # The detail says why: payment is off, the provider didn't answer, or a test key can't see a live payment.
        # With payment off, the run already fails for the missing key.
        if gateway is not None and is_stuck_at_hitpay(order, now):
            return f"{FAILED}: {error.detail} {STUCK_UNCHECKED}"
        return f"{LEFT_PENDING}: {error.detail}"
    order.refresh_from_db()
    if order.status == Order.Status.PAID:
        return "marked paid, it had been paid"
    if in_progress:
        return in_progress_outcome(order, now)
    if may_be_paid_late(order, now):
        return MAY_BE_PAID_LATE
    try:
        cancel_order(order, gateway)
    except PaymentInProgress:
        # Started since the check above. Before ValidationError, which it subclasses.
        return in_progress_outcome(order, now)
    except PaymentStillOpen:
        # Before ValidationError, which it subclasses.
        return NOT_CLOSED if may_be_paid_late(order, now, IN_PROGRESS_LIMIT) else STUCK_OPEN
    except OrderHoldsPayment:
        # Before ValidationError, which it subclasses. Cancelling would put paid goods back on sale.
        return f"{FAILED}: it has a paid payment, so it wasn't cancelled. Check its status in /admin/."
    except ValidationError as error:
        # Paid or cancelled by someone else since the query; nothing is left to do here.
        return f"left as it is: {error.detail.get('detail', error.detail)}"
    return "cancelled"


class Command(BaseCommand):
    help = (
        "Cancel pending orders that stayed unpaid past UNPAID_ORDER_HOURS, and return their stock. "
        "The deadline is UNPAID_ORDER_HOURS, the same one Pay now uses, so there is no --hours override."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="List the orders without changing anything.")
        parser.add_argument(
            "--provider",
            choices=Payment.Provider.values,
            help="Only handle the orders this provider charges. Schedule each provider by itself, so that a long run of "
            "paced HitPay calls doesn't hold up PayMongo's orders. Without it, a run handles them all.",
        )

    def handle(self, *args, **options) -> None:
        # No one is waiting on the run, so no time budget: each call to a provider gets the full timeout.
        chosen = options["provider"]
        providers = [Payment.Provider(chosen)] if chosen else list(Payment.Provider)
        gateways = {provider: get_gateway(provider, budget=None) for provider in providers}
        hitpay = gateways.get(Payment.Provider.HITPAY)
        if hitpay is not None:
            gateways[Payment.Provider.HITPAY] = PacedGateway(hitpay, HITPAY_CALL_INTERVAL)
        outcomes = expire_unpaid_orders(gateways, dry_run=options["dry_run"])
        count = failed = 0
        keyless = Counter()
        for order, outcome in outcomes:
            self.stdout.write(f"Order #{order.pk} (created {order.created_at:%Y-%m-%d %H:%M}): {outcome}")
            # Out now, so the scheduler's log has the line even if the run is then killed.
            self.stdout.flush()
            count += 1
            if outcome.startswith(FAILED):
                failed += 1
            elif outcome == MAY_BE_PAID_LATE:
                continue
            elif gateways[provider_for(order.currency)] is None and outcome.startswith(LEFT_PENDING):
                keyless[provider_for(order.currency)] += 1
        self.stdout.write(f"{count} overdue order(s).")
        # A non-zero exit, so the scheduler shows the run failed.
        if failed:
            raise CommandError(f"{failed} order(s) failed; see above.")
        if keyless:
            # No later run without a key can release them: their stock stays out of sale until one has it.
            raise CommandError(
                " ".join(
                    f"{orders} order(s) left pending because this run has {KEYLESS[provider]}"
                    for provider, orders in keyless.items()
                )
            )
