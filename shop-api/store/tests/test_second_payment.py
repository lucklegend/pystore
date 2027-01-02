"""Money HitPay took beside the payment the shop recorded, and accepted money on an order staff cancel."""
import hashlib
import hmac
import json
from dataclasses import replace

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from store.cancel_by_staff import flag_money
from store.models import Order, Payment
from store.payments import mark_refunded

from .factories import make_payment, make_product, make_user
from .test_admin_payments import PaymentAdminTestCase
from .test_cancel_hitpay import hitpay, make_request, make_sgd_order
from .test_views_payments import gateway_patch

SALT = "unit-test-salt"
WEBHOOK = "/api/payments/hitpay/webhook/"


@override_settings(HITPAY_SALT=SALT)
class CompletedEventTests(APITestCase):
    def setUp(self):
        cache.clear()  # throttle history lives in the cache
        self.order = make_sgd_order(make_user(), make_product(price="10.00"), status=Order.Status.PAID)
        self.gateway = hitpay()
        for patcher in gateway_patch(self.gateway):
            patcher.start()
            self.addCleanup(patcher.stop)

    def recorded(self, **overrides) -> Payment:
        fields = {"status": Payment.Status.PAID, "provider_payment_id": "A"}
        return make_request(self.order, **(fields | overrides))

    def send(self, *ids: str) -> int:
        body = {"id": "req_a", "status": "completed", "payments": [{"id": i, "status": "succeeded"} for i in ids]}
        raw = json.dumps(body).encode()
        signature = hmac.new(SALT.encode(), raw, hashlib.sha256).hexdigest()
        response = self.client.post(
            WEBHOOK, raw, content_type="application/json", headers={"Hitpay-Signature": signature}
        )
        return response.status_code

    def test_a_second_payment_on_a_paid_request_is_flagged_and_logged(self):
        payment = self.recorded()

        with self.assertLogs("store.gateway", "ERROR") as logs:
            self.assertEqual(self.send("A", "B"), 200)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertEqual(payment.flagged_for, "B")
        self.assertEqual(self.order.status, Order.Status.PAID)
        self.assertEqual(self.gateway.calls, [])
        self.assertIn("B", logs.output[0])

    def test_one_on_a_refunded_payment_is_flagged_and_keeps_its_refund_date(self):
        payment = self.recorded()
        mark_refunded([payment.pk])
        refunded_at = Payment.objects.get(pk=payment.pk).refunded_at

        self.send("A", "B")

        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertEqual(payment.refunded_at, refunded_at)

    def test_the_recorded_payment_alone_flags_nothing(self):
        payment = self.recorded()

        self.assertEqual(self.send("A"), 200)

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_an_event_that_lists_no_payment_flags_nothing(self):
        payment = self.recorded()

        self.assertEqual(self.send(), 200)

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_a_replay_after_staff_cleared_the_flag_stays_cleared_and_a_third_payment_does_not(self):
        payment = self.recorded()
        self.send("A", "B")
        Payment.objects.filter(pk=payment.pk).update(needs_refund=False)

        self.send("A", "B")
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

        self.send("A", "B", "C")
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

    def test_payments_flagged_before_a_refund_are_not_flagged_again_after_it(self):
        payment = make_request(self.order, needs_refund=True, flagged_for="A B")
        mark_refunded([payment.pk])

        self.send("A", "B")

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def pending_request_paid_with_a(self) -> Payment:
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.PENDING)
        payment = make_request(self.order)
        self.gateway.add("req_a")
        self.gateway.pay("req_a", "card")
        self.gateway.sessions["req_a"] = replace(
            self.gateway.sessions["req_a"],
            payment_id="A",
            amount=payment.amount,
            currency="SGD",
            reference=str(self.order.pk),
        )
        return payment

    def test_an_event_that_pays_the_order_still_flags_the_second_payment_it_names(self):
        payment = self.pending_request_paid_with_a()

        self.assertEqual(self.send("A", "B"), 200)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)
        self.assertTrue(payment.needs_refund)

    def test_a_flag_for_a_second_payment_outlives_the_confirmation_of_the_first(self):
        payment = self.pending_request_paid_with_a()
        self.gateway.unreachable.add("req_a")
        self.assertEqual(self.send("A", "B"), 503)
        self.gateway.unreachable.clear()

        self.assertEqual(self.send("A", "B"), 200)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertTrue(payment.needs_refund)

    def test_a_flag_for_the_same_payment_is_cleared_once_it_is_confirmed(self):
        payment = self.pending_request_paid_with_a()
        self.gateway.unreachable.add("req_a")
        self.send("A")
        self.gateway.unreachable.clear()

        self.send("A")

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertFalse(payment.needs_refund)


class StaffCancelTests(TestCase):
    """Payment A was accepted by hand, so its flag is cleared. Payment B is on the same order."""

    def setUp(self):
        self.order = make_sgd_order(make_user(), make_product(), status=Order.Status.PAID)
        self.accepted = make_request(self.order, "req_a", status=Payment.Status.EXPIRED, flagged_for="A")

    def pay_b(self, **overrides) -> Payment:
        return make_payment(
            self.order, "req_b", provider="hitpay", status=Payment.Status.PAID, provider_payment_id="B", **overrides
        )

    def assert_accepted_flagged(self, flagged: bool = True):
        self.accepted.refresh_from_db()
        self.assertEqual(self.accepted.needs_refund, flagged)

    def test_accepted_money_is_flagged_beside_a_paid_payment_already_flagged(self):
        self.pay_b(needs_refund=True)

        self.assertEqual(len(flag_money(self.order)), 1)
        self.assert_accepted_flagged()

    def test_accepted_money_is_flagged_beside_a_paid_payment_flagged_by_this_cancel(self):
        paid = self.pay_b()

        self.assertEqual(len(flag_money(self.order)), 2)
        self.assert_accepted_flagged()
        paid.refresh_from_db()
        self.assertTrue(paid.needs_refund)

    def test_cancelling_a_pending_order_leaves_a_cleared_flag_alone(self):
        self.order.status = Order.Status.PENDING

        self.assertEqual(flag_money(self.order), [])
        self.assert_accepted_flagged(False)

    def test_a_payment_flagged_for_a_second_one_warns_that_both_are_due_back(self):
        self.accepted.delete()
        self.pay_b(needs_refund=True, flagged_for="C")

        [warning] = flag_money(self.order)

        self.assertIn("refund both", warning)


class PaymentsListTests(PaymentAdminTestCase):
    def test_a_refunded_payment_with_a_second_one_awaits_a_refund_and_names_it(self):
        order = make_sgd_order(make_user(), make_product(), status=Order.Status.PAID)
        make_request(
            order,
            status=Payment.Status.PAID,
            provider_payment_id="A",
            flagged_for="B",
            needs_refund=True,
            refunded_at=timezone.now(),
        )

        response = self.client.get("/admin/store/payment/?refund=awaiting")

        self.assertContains(response, "Awaiting refund (second payment: B)")
