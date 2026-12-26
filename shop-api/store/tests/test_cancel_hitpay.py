"""Cancelling an SGD order whose HitPay request may still be payable. Nothing reaches HitPay."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from store.management.commands.expire_unpaid_orders import NOT_CLOSED as JOB_NOT_CLOSED
from store.management.commands.expire_unpaid_orders import STUCK_OPEN, expire_unpaid_orders
from store.models import Order, Payment
from store.services import NOT_CANCELLABLE, NOT_CLOSED

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway
from .test_views_payments import cancel_url, gateway_patch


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
