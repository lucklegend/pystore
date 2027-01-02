"""The expire_unpaid_orders job, run through call_command with the gateway swapped for a fake."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from store.management.commands.expire_unpaid_orders import expire_unpaid_orders
from store.models import Order, Payment
from store.payments import start_payment

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway
from .test_admin_order_status import row
from .test_admin_payments import CHANGELIST, PaymentAdminTestCase, pay, posted_form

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

    def test_a_pending_order_holding_a_paid_payment_is_an_error_and_is_left_as_it_is(self):
        order = self.overdue(quantity=2)
        make_payment(order, "cs_1", status=Payment.Status.PAID)
        out = StringIO()

        with mock.patch(f"{COMMAND}.get_gateway", return_value=FakeGateway()):
            with self.assertRaisesRegex(CommandError, "1 order\\(s\\) failed"):
                call_command("expire_unpaid_orders", stdout=out)

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertIn(f"Order #{order.pk}", out.getvalue())
        self.assertIn(": error: it has a paid payment, so it wasn't cancelled.", out.getvalue())
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock, 5)

    def test_the_paid_payment_error_is_not_reported_as_the_left_as_it_is_outcome(self):
        # OrderHoldsPayment is a ValidationError, so the order of the two except clauses matters.
        order = self.overdue()
        make_payment(order, "cs_1", status=Payment.Status.PAID)

        (_, outcome), = expire_unpaid_orders({Payment.Provider.PAYMONGO: FakeGateway()})

        self.assertTrue(outcome.startswith("error"), outcome)
        self.assertNotIn("left as it is", outcome)

    def test_a_pending_order_whose_only_paid_payment_was_refunded_is_cancelled(self):
        order = self.overdue(quantity=2)
        make_payment(order, "cs_1", status=Payment.Status.PAID, refunded_at=timezone.now())

        output = self.run_job(FakeGateway())

        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertIn(f"Order #{order.pk}", output)
        self.assertIn(": cancelled", output)
        self.assertNotIn("error", output)
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.product.stock, 7)

    def test_a_second_payment_on_a_pending_order_holding_a_paid_payment_is_flagged_and_the_order_left_pending(self):
        order = self.overdue(quantity=2)
        first = make_payment(order, "cs_1", status=Payment.Status.PAID)
        second = make_payment(order, "cs_2")
        gateway = FakeGateway()
        gateway.add("cs_2")
        gateway.pay("cs_2")
        out = StringIO()

        with mock.patch(f"{COMMAND}.get_gateway", return_value=gateway):
            with self.assertRaisesRegex(CommandError, "1 order\\(s\\) failed"):
                call_command("expire_unpaid_orders", stdout=out)

        for payment in (first, second, order, self.product):
            payment.refresh_from_db()
        self.assertEqual((second.status, second.needs_refund), (Payment.Status.PAID, True))
        self.assertEqual((first.status, first.needs_refund), (Payment.Status.PAID, False))
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock, 5)
        self.assertIn(": error: it has a paid payment, so it wasn't cancelled.", out.getvalue())

    def test_a_session_started_while_the_job_was_expiring_is_closed_too(self):
        # API CR-3 through the job: Pay in another tab, pressed just inside the deadline while the job
        # picked the order up by a clock a few minutes ahead.
        order = self.overdue(hours=23.9)
        make_payment(order, "cs_old")
        gateway = FakeGateway()
        gateway.add("cs_old")
        gateway.during_expire = lambda: start_payment(order, self.user, gateway)

        gateways = {Payment.Provider.PAYMONGO: gateway}

        outcomes = list(expire_unpaid_orders(gateways, now=timezone.now() + timedelta(minutes=10)))

        order.refresh_from_db()
        self.assertEqual([outcome for _, outcome in outcomes], ["cancelled"])
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(
            dict(Payment.objects.filter(order=order).values_list("session_id", "status")),
            {"cs_old": "expired", "cs_new1": "expired"},
        )
        self.assertEqual(gateway.sessions["cs_new1"].status, "expired")


@override_settings(UNPAID_ORDER_HOURS=24)
class StaleAdminSaveThenExpiryTests(PaymentAdminTestCase):
    def test_an_order_paid_while_a_changelist_was_open_survives_the_next_run(self):
        # API CR-1 end to end: the changelist was rendered with A pending, A was paid, then a save
        # of another row went through. The job then finds A overdue.
        a = self.order()
        payment = make_payment(a, "cs_a")
        b = self.order()
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        pay(payment)
        self.client.post(CHANGELIST, data | {f"{row(data, b)}-status": ["shipped"], "_save": ["Save"]})
        age(a, 25)
        self.product.refresh_from_db()
        stock = self.product.stock

        with mock.patch(f"{COMMAND}.get_gateway", return_value=FakeGateway()):
            call_command("expire_unpaid_orders", stdout=StringIO())

        a.refresh_from_db()
        payment.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(a.status, Order.Status.PAID)
        self.assertEqual(self.product.stock, stock)
        self.assertEqual((payment.status, payment.needs_refund), (Payment.Status.PAID, False))

    def test_an_order_staff_cancelled_for_a_refund_is_left_flagged_by_the_job_and_the_stock_is_untouched(self):
        # The admin's cancel and the job agree on a paid order: the job only ever picks up pending ones.
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)
        data = posted_form(self.client.get(f"{CHANGELIST}{order.pk}/change/"), "order_form")
        self.client.post(f"{CHANGELIST}{order.pk}/change/", data | {"status": ["cancelled"], "_save": ["Save"]})
        age(order, 25)
        self.product.refresh_from_db()
        stock = self.product.stock

        with mock.patch(f"{COMMAND}.get_gateway", return_value=FakeGateway()):
            call_command("expire_unpaid_orders", stdout=StringIO())

        order.refresh_from_db()
        payment.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual((payment.status, payment.needs_refund), (Payment.Status.PAID, True))
        self.assertEqual(self.product.stock, stock)
