"""The Payments report's totals: money received, refunded and awaiting a refund, per mode and currency."""
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, DecimalField, Q, QuerySet, Sum
from django.db.models.functions import Coalesce

from .models import Payment

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class PaymentTotal:
    """Paid payments of one mode and currency. Modes and currencies are never added together."""

    mode: str
    mode_label: str
    currency: str
    received_count: int
    received: Decimal
    refunded_count: int
    refunded: Decimal
    awaiting_refund_count: int
    awaiting_refund: Decimal

    @property
    def net(self) -> Decimal:
        return self.received - self.refunded


def payment_totals(payments: QuerySet[Payment]) -> list[PaymentTotal]:
    """One row per (mode, currency) of the paid payments in `payments`, live first, in one query.

    Open and expired sessions took no money, so they are left out. A refunded payment stays paid, so it is
    counted as received and again as refunded, and `net` subtracts it.
    """
    refunded = Q(refunded_at__isnull=False)
    awaiting = Q(needs_refund=True, refunded_at__isnull=True)

    def money(condition: Q | None = None) -> Coalesce:
        return Coalesce(Sum("amount", filter=condition), ZERO, output_field=DecimalField())

    # order_by() clears Payment.Meta.ordering, which would otherwise join the GROUP BY and split the rows.
    rows = (
        payments.filter(status=Payment.Status.PAID)
        .order_by()
        .values("mode", "currency")
        .annotate(
            received_count=Count("pk"),
            received=money(),
            refunded_count=Count("pk", filter=refunded),
            refunded_sum=money(refunded),
            awaiting_refund_count=Count("pk", filter=awaiting),
            awaiting_refund_sum=money(awaiting),
        )
    )
    totals = [
        PaymentTotal(
            mode=row["mode"],
            mode_label=Payment.Mode(row["mode"]).label,
            currency=row["currency"],
            received_count=row["received_count"],
            received=row["received"],
            refunded_count=row["refunded_count"],
            refunded=row["refunded_sum"],
            awaiting_refund_count=row["awaiting_refund_count"],
            awaiting_refund=row["awaiting_refund_sum"],
        )
        for row in rows
    ]
    return sorted(totals, key=lambda total: (total.mode != Payment.Mode.LIVE, total.currency))
