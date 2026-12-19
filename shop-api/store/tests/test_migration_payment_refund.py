"""Migration 0005 adds a refund date to payments, and payments recorded before it keep everything they had."""
from decimal import Decimal

from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from store.models import Payment

BEFORE = ("store", "0004_payment")


class ExistingPaymentsSurviveTests(TransactionTestCase):
    def tearDown(self):
        # Leave the test database fully migrated for whatever runs next.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_payments_recorded_before_it_are_kept_and_none_counts_as_refunded(self):
        executor = MigrationExecutor(connection)
        executor.migrate([BEFORE])
        old_apps = executor.loader.project_state([BEFORE]).apps
        app_label, model_name = settings.AUTH_USER_MODEL.split(".")
        user = old_apps.get_model(app_label, model_name).objects.create(username="legacy-payer")
        order = old_apps.get_model("store", "Order").objects.create(user=user, status="paid")
        old_payment = old_apps.get_model("store", "Payment")
        paid = old_payment.objects.create(
            order=order, mode="live", session_id="cs_old_paid", checkout_url="https://checkout.example/cs_old_paid",
            amount=Decimal("120.00"), currency="PHP", status="paid", method="gcash", provider_payment_id="pay_old",
            needs_refund=True,
        )
        unpaid = old_payment.objects.create(
            order=order, mode="test", session_id="cs_old_open", checkout_url="https://checkout.example/cs_old_open",
            amount=Decimal("120.00"), currency="PHP",
        )

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        kept = Payment.objects.get(pk=paid.pk)
        self.assertIsNone(kept.refunded_at)
        self.assertEqual((kept.status, kept.method, kept.provider_payment_id), ("paid", "gcash", "pay_old"))
        self.assertEqual((kept.amount, kept.mode, kept.needs_refund), (Decimal("120.00"), "live", True))
        self.assertIsNone(Payment.objects.get(pk=unpaid.pk).refunded_at)
        self.assertEqual(Payment.objects.count(), 2)
