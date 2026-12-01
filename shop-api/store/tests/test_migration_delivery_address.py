"""The delivery-address migrations only add things, and orders placed before them survive."""
from django.conf import settings
from django.db import connection, migrations
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase, TransactionTestCase

BEFORE = ("store", "0001_initial")
ADDRESS_MIGRATIONS = (("store", "0002_delivery_address"), ("store", "0003_address_label_choices"))
ADDITIVE = (migrations.CreateModel, migrations.AddField, migrations.AddConstraint, migrations.AlterField)


class MigrationShapeTests(SimpleTestCase):
    def load(self, key):
        # No connection: only the migration files are read, so no database is touched.
        loader = MigrationLoader(None, load=False)
        loader.load_disk()
        return loader.disk_migrations[key]

    def test_nothing_is_removed_renamed_or_rewritten(self):
        for key in ADDRESS_MIGRATIONS:
            for operation in self.load(key).operations:
                with self.subTest(migration=key[1], operation=type(operation).__name__):
                    self.assertIsInstance(operation, ADDITIVE)

    def test_the_only_change_to_existing_orders_is_new_columns_that_default_to_blank(self):
        order_changes = [
            operation
            for key in ADDRESS_MIGRATIONS
            for operation in self.load(key).operations
            if getattr(operation, "model_name", "") == "order"
        ]

        self.assertTrue(order_changes)
        for operation in order_changes:
            with self.subTest(field=operation.name):
                self.assertIsInstance(operation, migrations.AddField)
                self.assertTrue(operation.name.startswith("shipping_"))
                self.assertEqual(operation.field.default, "")
                self.assertTrue(operation.field.blank)

    def test_every_other_change_is_to_the_new_address_table(self):
        for key in ADDRESS_MIGRATIONS:
            for operation in self.load(key).operations:
                if getattr(operation, "model_name", "") == "order":
                    continue
                with self.subTest(migration=key[1], operation=type(operation).__name__):
                    name = getattr(operation, "model_name", None) or operation.name
                    self.assertEqual(name.lower(), "deliveryaddress")


class LegacyOrderSurvivesTests(TransactionTestCase):
    def tearDown(self):
        # Leave the test database fully migrated for whatever runs next.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_an_order_placed_before_addresses_existed_is_kept_with_an_empty_snapshot(self):
        executor = MigrationExecutor(connection)
        executor.migrate([BEFORE])
        old_apps = executor.loader.project_state([BEFORE]).apps
        app_label, model_name = settings.AUTH_USER_MODEL.split(".")
        user = old_apps.get_model(app_label, model_name).objects.create(username="legacy-shopper")
        old_order = old_apps.get_model("store", "Order").objects.create(user=user, status="shipped")

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        from store.models import Order

        order = Order.objects.get(pk=old_order.pk)
        self.assertEqual(order.status, "shipped")
        self.assertEqual(order.user_id, user.pk)
        self.assertEqual(order.shipping_line1, "")
        self.assertEqual(order.shipping_country, "")
        self.assertIsNone(order.shipping_address)
