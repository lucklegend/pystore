"""Cancelling an SGD order whose HitPay request may still be payable. Nothing reaches HitPay."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle

from store.management.commands.expire_unpaid_orders import NOT_CLOSED as JOB_NOT_CLOSED
from store.management.commands.expire_unpaid_orders import (
    LEFT_PENDING,
    STUCK_OPEN,
    STUCK_UNCHECKED,
    expire_unpaid_orders,
)
from store.models import Order, Payment
from store.services import NOT_CANCELLABLE, NOT_CLOSED

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway
from .test_views_payments import cancel_url, check_url, gateway_patch


def make_sgd_order(user, product, **overrides) -> Order:
    order = make_order(user, [(product, 2)], **overrides)
    Order.objects.filter(pk=order.pk).update(currency=Order.Currency.SGD)
    order.refresh_from_db()
    return order


def make_request(order: Order, session_id: str = "req_a", **overrides) -> Payment:
    return make_payment(order, session_id, provider=Payment.Provider.HITPAY, currency="SGD", **overrides)


def hitpay() -> FakeGateway:
    return FakeGateway(provider=Payment.Provider.HITPAY)


class CancelEndpointTests(APITestCase):
    def setUp(self):
        cache.clear()  # throttle history lives in the cache
        self.user = make_user()
        self.product = make_product(price="10.00", stock=5)
        self.order = make_sgd_order(self.user, self.product)
        self.client.force_authenticate(self.user)

    def cancel(self, gateway: FakeGateway | None, order: Order | None = None):
        views, webhook = gateway_patch(gateway)
        with views, webhook:
            return self.client.post(cancel_url((order or self.order).pk))

    def assert_refused(self, response):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], NOT_CLOSED)
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)
        self.assertEqual(self.product.stock, 5)

    def assert_cancelled(self, response):
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CANCELLED)
        self.assertEqual(self.product.stock, 7)

    def test_an_open_request_refuses_the_cancel_while_hitpay_is_off(self):
        make_request(self.order)

        self.assert_refused(self.cancel(None))

    def test_staff_are_refused_through_the_api_too(self):
        make_request(self.order)
        self.client.force_authenticate(make_user(is_staff=True))

        self.assert_refused(self.cancel(None))

    def test_an_order_without_an_open_request_is_cancelled_while_hitpay_is_off(self):
        make_request(self.order, status=Payment.Status.EXPIRED)

        self.assert_cancelled(self.cancel(None))

    def test_a_request_hitpay_does_not_answer_about_refuses_the_cancel(self):
        make_request(self.order)
        gateway = hitpay()
        gateway.add("req_a")
        gateway.unreachable.add("req_a")

        self.assert_refused(self.cancel(gateway))

    def test_a_request_hitpay_will_not_delete_refuses_the_cancel(self):
        make_request(self.order)
        gateway = hitpay()
        gateway.add("req_a")
        gateway.cannot_expire.add("req_a")

        self.assert_refused(self.cancel(gateway))

    def test_a_refused_cancel_goes_through_once_hitpay_answers(self):
        make_request(self.order)
        gateway = hitpay()
        gateway.add("req_a")
        self.assert_refused(self.cancel(None))

        self.assert_cancelled(self.cancel(gateway))
        self.assertEqual(gateway.called("expire"), ["req_a"])

    def test_a_request_made_during_the_cancel_refuses_it_until_the_next_try(self):
        make_request(self.order)
        gateway = hitpay()
        gateway.add("req_a")
        gateway.add("req_b")
        gateway.during_expire = lambda: make_request(self.order, "req_b")

        self.assert_refused(self.cancel(gateway))
        self.assert_cancelled(self.cancel(gateway))

    def test_repeated_cancels_are_throttled_before_hitpay_is_asked_and_leave_pay_its_own_allowance(self):
        make_request(self.order)
        gateway = hitpay()
        gateway.add("req_a")
        gateway.unreachable.add("req_a")
        allowed, _ = ScopedRateThrottle().parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["cancel"])
        for _ in range(allowed):
            self.assert_refused(self.cancel(gateway))
        asked = len(gateway.calls)

        throttled = self.cancel(gateway)
        with gateway_patch(gateway)[0]:
            check = self.client.post(check_url(self.order.pk))

        self.assertEqual(throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertNotEqual(check.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(gateway.calls[asked:], [("retrieve", "req_a")])

    def test_an_order_no_longer_pending_keeps_its_own_refusal(self):
        paid = make_sgd_order(self.user, self.product, status=Order.Status.PAID)
        make_request(paid)

        self.assertEqual(self.cancel(None, paid).data["detail"], NOT_CANCELLABLE)

    def test_an_open_paymongo_session_still_does_not_stop_a_cancel_while_paymongo_is_off(self):
        self.order = make_order(self.user, [(self.product, 2)])
        make_payment(self.order, "cs_a")

        self.assert_cancelled(self.cancel(None))


@override_settings(UNPAID_ORDER_HOURS=24)
class ExpiryJobTests(TestCase):
    def run_job(self, hours: int) -> tuple[Order, str]:
        order = make_sgd_order(make_user(), make_product())
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=hours))
        make_request(order, age_minutes=hours * 60)
        gateway = hitpay()
        gateway.add("req_a")
        gateway.cannot_expire.add("req_a")
        gateways = {Payment.Provider.PAYMONGO: None, Payment.Provider.HITPAY: gateway}
        [(_, outcome)] = expire_unpaid_orders(gateways)
        order.refresh_from_db()
        return order, outcome

    def test_an_order_whose_request_cannot_be_closed_is_left_for_the_next_run(self):
        order, outcome = self.run_job(hours=30)

        self.assertEqual(outcome, JOB_NOT_CLOSED)
        self.assertEqual(order.status, Order.Status.PENDING)

    def test_one_that_still_cannot_be_closed_a_day_later_is_an_error(self):
        order, outcome = self.run_job(hours=49)

        self.assertEqual(outcome, STUCK_OPEN)
        self.assertEqual(order.status, Order.Status.PENDING)


@override_settings(UNPAID_ORDER_HOURS=24)
class UncheckablePaymentTests(TestCase):
    """The job, for an order whose provider can't be asked about its payment."""

    def overdue(self, hours: int, make=make_sgd_order, provider=Payment.Provider.HITPAY, **overrides) -> Order:
        order = make(make_user(), [(make_product(), 1)]) if make is make_order else make(make_user(), make_product())
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=hours))
        make_payment(order, "req_a", provider=provider, age_minutes=hours * 60, **overrides)
        return order

    def outcome(self, order: Order, gateway: FakeGateway | None) -> str:
        gateways = {provider: None for provider in Payment.Provider}
        gateways[order.payments.get().provider] = gateway
        [(_, outcome)] = expire_unpaid_orders(gateways)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        return outcome

    def unreachable(self, provider=Payment.Provider.HITPAY) -> FakeGateway:
        gateway = FakeGateway(provider=provider)
        gateway.unreachable.add("req_a")
        return gateway

    def test_within_a_day_of_the_deadline_it_waits_for_the_next_run(self):
        self.assertTrue(self.outcome(self.overdue(30), self.unreachable()).startswith(LEFT_PENDING))

    def test_after_that_it_is_an_error_and_the_order_stays_pending(self):
        outcome = self.outcome(self.overdue(49), self.unreachable())

        self.assertTrue(outcome.startswith("error"))
        self.assertIn(STUCK_UNCHECKED, outcome)

    def test_a_live_request_under_a_sandbox_key_is_an_error_too(self):
        outcome = self.outcome(self.overdue(49, mode=Payment.Mode.LIVE), hitpay())

        self.assertIn(STUCK_UNCHECKED, outcome)

    def test_the_run_exits_non_zero(self):
        self.overdue(49)
        gateways = {Payment.Provider.PAYMONGO: None, Payment.Provider.HITPAY: self.unreachable()}
        with patch(
            "store.management.commands.expire_unpaid_orders.get_gateway",
            side_effect=lambda provider, **_: gateways[provider],
        ):
            with self.assertRaisesMessage(CommandError, "1 order(s) failed"):
                call_command("expire_unpaid_orders", stdout=StringIO())

    def test_with_hitpay_off_it_stays_left_pending_for_the_missing_key_message(self):
        self.assertTrue(self.outcome(self.overdue(49), None).startswith(LEFT_PENDING))

    def test_a_paymongo_order_stays_left_pending_however_old(self):
        order = self.overdue(2000, make=make_order, provider=Payment.Provider.PAYMONGO)

        self.assertTrue(self.outcome(order, self.unreachable("paymongo")).startswith(LEFT_PENDING))
