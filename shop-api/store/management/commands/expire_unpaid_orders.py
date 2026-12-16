import logging
from collections.abc import Iterator
from datetime import datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from store.models import Order
from store.payments import Gateway, PaymentUnavailable, check_payment, get_gateway
from store.services import OrderHoldsPayment, cancel_order

logger = logging.getLogger(__name__)

# Starts every outcome of an order the run couldn't handle.
FAILED = "error"
# Starts every outcome of an order left for a later run.
LEFT_PENDING = "left pending"


def expire_unpaid_orders(gateway: Gateway | None, *, dry_run: bool = False, now: datetime | None = None) -> Iterator[tuple[Order, str]]:
    """Cancel every pending order past its time to pay, and say what became of each as it happens.

    The deadline is Order.pay_by's, UNPAID_ORDER_HOURS after the order was placed, the same one past
    which start_payment refuses, so the job never cancels an order its shopper may still pay for. That
    is also why it has no --hours option: a shorter deadline would cancel orders still allowed to pay.
    An order's unpaid PayMongo sessions, open or recorded expired, are checked first: one found paid
    is marked paid, not cancelled, and one that can't be checked is left for the next run rather than
    risk cancelling money already taken. With no gateway, that leaves every order with an open session
    pending. cancel_order then expires the open sessions and returns the stock. An order that fails in
    any other way is reported and passed by, so the rest still run. A dry run changes and contacts nothing.
    """
    cutoff = (now or timezone.now()) - timedelta(hours=settings.UNPAID_ORDER_HOURS)
    overdue = Order.objects.filter(status=Order.Status.PENDING, created_at__lt=cutoff).order_by("pk")
    for order in overdue:
        if dry_run:
            yield order, "would cancel"
            continue
        try:
            yield order, expire(order, gateway)
        except Exception as error:
            logger.exception("Couldn't expire order %s", order.pk)
            yield order, f"{FAILED}: {error!r}"


def expire(order: Order, gateway: Gateway | None) -> str:
    try:
        check_payment(order, gateway)
    except PaymentUnavailable as error:
        # The detail says why: payment is off, PayMongo didn't answer, or a test key can't see a live payment.
        return f"{LEFT_PENDING}: {error.detail}"
    order.refresh_from_db()
    if order.status == Order.Status.PAID:
        return "marked paid, it had been paid"
    try:
        cancel_order(order, gateway)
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

    def handle(self, *args, **options) -> None:
        # No one is waiting on the run, so no time budget: each PayMongo call gets the full timeout.
        gateway = get_gateway(budget=None)
        outcomes = expire_unpaid_orders(gateway, dry_run=options["dry_run"])
        count = failed = keyless = 0
        for order, outcome in outcomes:
            self.stdout.write(f"Order #{order.pk} (created {order.created_at:%Y-%m-%d %H:%M}): {outcome}")
            # Out now, so the scheduler's log has the line even if the run is then killed.
            self.stdout.flush()
            count += 1
            if outcome.startswith(FAILED):
                failed += 1
            elif gateway is None and outcome.startswith(LEFT_PENDING):
                keyless += 1
        self.stdout.write(f"{count} overdue order(s).")
        # A non-zero exit, so the scheduler shows the run failed.
        if failed:
            raise CommandError(f"{failed} order(s) failed; see above.")
        if keyless:
            # No later run without a key can release them: their stock stays out of sale until one has it.
            raise CommandError(
                f"{keyless} order(s) left pending because this run has no PayMongo secret key. "
                "Set PAYMONGO_SECRET_KEY in shop-api/.env."
            )
