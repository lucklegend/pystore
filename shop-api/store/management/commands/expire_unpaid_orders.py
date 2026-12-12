from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from store.models import Order
from store.payments import Gateway, PaymentUnavailable, check_payment, get_gateway
from store.services import cancel_order


def expire_unpaid_orders(
    gateway: Gateway | None, hours: int, *, dry_run: bool = False, now=None
) -> list[tuple[Order, str]]:
    """Cancel every pending order created more than `hours` ago, and say what became of each.

    An order's unpaid PayMongo sessions, open or recorded expired, are checked first: one found paid
    is marked paid, not cancelled, and one that can't be checked is left for the next run rather than
    risk cancelling money already taken. cancel_order then expires the open sessions and returns the stock.
    With no gateway the overdue orders are still cancelled. A dry run changes and contacts nothing.
    """
    cutoff = (now or timezone.now()) - timedelta(hours=hours)
    overdue = Order.objects.filter(status=Order.Status.PENDING, created_at__lt=cutoff).order_by("pk")
    outcomes = []
    for order in overdue:
        if dry_run:
            outcomes.append((order, "would cancel"))
            continue
        if gateway is not None:
            try:
                check_payment(order, gateway)
            except PaymentUnavailable as error:
                # The detail says why: PayMongo didn't answer, or a test key can't see a live payment.
                outcomes.append((order, f"left pending: {error.detail}"))
                continue
            order.refresh_from_db()
            if order.status == Order.Status.PAID:
                outcomes.append((order, "marked paid, it had been paid"))
                continue
        try:
            cancel_order(order, gateway)
        except ValidationError as error:
            # Paid or cancelled by someone else since the query; nothing is left to do here.
            outcomes.append((order, f"left as it is: {error.detail.get('detail', error.detail)}"))
            continue
        outcomes.append((order, "cancelled"))
    return outcomes


class Command(BaseCommand):
    help = "Cancel pending orders that stayed unpaid past UNPAID_ORDER_HOURS, and return their stock."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--hours",
            type=int,
            default=settings.UNPAID_ORDER_HOURS,
            help="Hours an order may stay unpaid (default: UNPAID_ORDER_HOURS, %(default)s).",
        )
        parser.add_argument("--dry-run", action="store_true", help="List the orders without changing anything.")

    def handle(self, *args, **options) -> None:
        if options["hours"] < 1:
            raise CommandError("--hours must be at least 1.")
        outcomes = expire_unpaid_orders(get_gateway(), options["hours"], dry_run=options["dry_run"])
        for order, outcome in outcomes:
            self.stdout.write(f"Order #{order.pk} (created {order.created_at:%Y-%m-%d %H:%M}): {outcome}")
        self.stdout.write(f"{len(outcomes)} overdue order(s).")
