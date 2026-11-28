"""The SQLite write-lock setting that keeps racing address saves from failing with a 500.

store.addresses relies on it: select_for_update() does nothing on SQLite, so what makes two
overlapping saves queue up (and the second one see the cap) is BEGIN IMMEDIATE on the first query.
"""
from django.conf import settings
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from store.addresses import create_address

from .factories import make_user
from .test_addresses import address_data


class TransactionModeSettingTests(SimpleTestCase):
    def test_the_default_database_takes_the_write_lock_when_a_transaction_begins(self):
        self.assertEqual(settings.DATABASES["default"]["OPTIONS"]["transaction_mode"], "IMMEDIATE")

    def test_the_read_only_legacy_database_is_left_alone(self):
        # BEGIN IMMEDIATE fails on a read-only database, which would break import_legacy_cms.
        self.assertNotIn("transaction_mode", settings.DATABASES["legacy_cms"].get("OPTIONS", {}))


class SavingAnAddressBeginsImmediateTests(TransactionTestCase):
    def test_the_outermost_transaction_of_an_address_save_is_begin_immediate(self):
        user = make_user()

        with CaptureQueriesContext(connection) as queries:
            create_address(user, address_data())

        statements = [query["sql"] for query in queries.captured_queries]
        self.assertEqual(statements[0], "BEGIN IMMEDIATE")
