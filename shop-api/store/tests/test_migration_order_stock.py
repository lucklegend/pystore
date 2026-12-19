"""Migration 0006 records where each existing order's stock is, from the status it has."""
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from store.models import Order

BEFORE = ("store", "0005_payment_refunded_at")


class ExistingOrdersTests(TransactionTestCase):
    def tearDown(self):
        # Leave the test database fully migrated for whatever runs next.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_each_existing_order_gets_the_stock_state_its_status_implies(self):
        executor = MigrationExecutor(connection)
        executor.migrate([BEFORE])
        old_apps = executor.loader.project_state([BEFORE]).apps
        app_label, model_name = settings.AUTH_USER_MODEL.split(".")
        user = old_apps.get_model(app_label, model_name).objects.create(username="legacy-shopper")
        for status in ("pending", "paid", "shipped", "cancelled"):
            old_apps.get_model("store", "Order").objects.create(user=user, status=status)

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

        self.assertEqual(
            dict(Order.objects.values_list("status", "stock_state")),
            {"pending": "held", "paid": "held", "shipped": "shipped", "cancelled": "returned"},
        )
