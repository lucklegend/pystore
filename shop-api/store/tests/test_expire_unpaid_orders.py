"""The expire_unpaid_orders job, run through call_command with the gateway swapped for a fake."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from store.models import Order, Payment
from store.tests.factories import make_order, make_payment, make_product, make_user
from store.tests.fake_gateway import FakeGateway

COMMAND = "store.management.commands.expire_unpaid_orders"


def age(order: Order, hours: float) -> Order:
    Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=hours))
    order.refresh_from_db()
    return order


@override_settings(UNPAID_ORDER_HOURS=24)
class ExpireUnpaidOrdersTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.product = make_product(stock=5)

    def run_job(self, gateway, *args) -> str:
        out = StringIO()
        with mock.patch(f"{COMMAND}.get_gateway", return_value=gateway):
            call_command("expire_unpaid_orders", *args, stdout=out)
        return out.getvalue()

    def overdue(self, hours: float = 25, quantity: int = 2) -> Order:
        return age(make_order(self.user, [(self.product, quantity)]), hours)

    def test_an_order_past_the_deadline_is_cancelled_and_its_stock_returned(self):
        order = self.overdue(quantity=2)

        output = self.run_job(FakeGateway())

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.product.stock, 7)
        self.assertIn("cancelled", output)

    def test_a_younger_order_is_untouched(self):
        order = self.overdue(hours=23)

        self.run_job(FakeGateway())

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock, 5)

    def test_the_deadline_follows_the_setting(self):
        order = self.overdue(hours=3)

        with override_settings(UNPAID_ORDER_HOURS=2):
            self.run_job(FakeGateway())

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_an_order_that_is_not_pending_is_never_touched(self):
        paid = age(make_order(self.user, [(self.product, 1)], status=Order.Status.PAID), 48)

        self.run_job(FakeGateway())

        paid.refresh_from_db()
        self.assertEqual(paid.status, Order.Status.PAID)

    def test_a_dry_run_changes_and_contacts_nothing(self):
        order = self.overdue()
        make_payment(order, "cs_1")
        gateway = FakeGateway()
        gateway.add("cs_1")

        output = self.run_job(gateway, "--dry-run")

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(gateway.calls, [])
        self.assertIn("would cancel", output)

    def test_an_order_the_gateway_reports_paid_becomes_paid_not_cancelled(self):
        order = self.overdue()
        make_payment(order, "cs_1")
        gateway = FakeGateway()
        gateway.add("cs_1")
        gateway.pay("cs_1")

        output = self.run_job(gateway)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(self.product.stock, 5)
        self.assertIn("marked paid", output)

    def test_an_open_session_is_expired_when_the_order_is_cancelled(self):
        order = self.overdue()
        payment = make_payment(order, "cs_1")
        gateway = FakeGateway()
        gateway.add("cs_1")

        self.run_job(gateway)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.EXPIRED)
        self.assertEqual(gateway.called("expire"), ["cs_1"])

    def test_an_unreachable_gateway_leaves_the_order_pending_and_says_why(self):
        order = self.overdue()
        make_payment(order, "cs_1")
        gateway = FakeGateway()
        gateway.add("cs_1")
        gateway.unreachable.add("cs_1")

        output = self.run_job(gateway)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock, 5)
        self.assertIn("left pending: ", output)

    def test_a_live_session_under_a_test_key_is_left_pending(self):
        order = self.overdue()
        make_payment(order, "cs_live", mode=Payment.Mode.LIVE)
        gateway = FakeGateway(live=False)
        gateway.add("cs_live")

        output = self.run_job(gateway)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertIn("left pending: ", output)
        self.assertEqual(gateway.called("expire"), [])

    def test_a_run_with_no_key_still_cancels_orders_with_no_session(self):
        order = self.overdue()

        output = self.run_job(None)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertIn("1 overdue order(s).", output)

    def test_a_run_with_no_key_exits_non_zero_when_an_order_with_an_open_session_stays_pending(self):
        order = self.overdue()
        make_payment(order, "cs_1")

        with self.assertRaisesRegex(CommandError, "no PayMongo secret key"):
            self.run_job(None)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)

    def test_a_pending_order_left_by_a_keyed_run_does_not_fail_the_run(self):
        self.overdue()
        order = self.overdue()
        make_payment(order, "cs_1")
        gateway = FakeGateway()
        gateway.add("cs_1")
        gateway.unreachable.add("cs_1")

        self.run_job(gateway)

    def test_an_order_that_fails_is_reported_the_rest_still_run_and_the_exit_is_non_zero(self):
        broken = self.overdue()
        fine = self.overdue()
        real = __import__("store.services", fromlist=["cancel_order"]).cancel_order

        def cancel(order, gateway):
            if order.pk == broken.pk:
                raise RuntimeError("database went away")
            return real(order, gateway)

        out = StringIO()
        with mock.patch(f"{COMMAND}.get_gateway", return_value=FakeGateway()), mock.patch(
            f"{COMMAND}.cancel_order", side_effect=cancel
        ):
            with self.assertRaisesRegex(CommandError, "1 order\\(s\\) failed"):
                call_command("expire_unpaid_orders", stdout=out)

        broken.refresh_from_db()
        fine.refresh_from_db()
        self.assertEqual(broken.status, Order.Status.PENDING)
        self.assertEqual(fine.status, Order.Status.CANCELLED)
        self.assertIn("error", out.getvalue())
