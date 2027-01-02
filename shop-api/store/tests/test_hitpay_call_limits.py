"""How many calls to HitPay one shopper can cause: the limit covers the whole shop."""
from dataclasses import replace
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from store.management.commands.expire_unpaid_orders import expire_unpaid_orders
from store.models import Order, Payment
from store.payments import TOO_MANY_REQUESTS

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway
from .test_cancel_hitpay import hitpay, make_request, make_sgd_order
from .test_views_payments import check_url, gateway_patch, pay_url


class CallLimitTests(APITestCase):
    def setUp(self):
        cache.clear()  # throttle history lives in the cache
        self.user = make_user()
        self.product = make_product(price="100.00")
        self.client.force_authenticate(self.user)

    def use(self, gateway: FakeGateway) -> FakeGateway:
        for patcher in gateway_patch(gateway):
            patcher.start()
            self.addCleanup(patcher.stop)
        return gateway

    def add_expired(self, order: Order, gateway: FakeGateway, count: int, make) -> None:
        """`count` expired sessions, old_1 the newest."""
        for age in range(1, count + 1):
            make(order, f"old_{age}", status=Payment.Status.EXPIRED, age_minutes=age)
            gateway.add(f"old_{age}", "expired")

    def test_a_check_asks_hitpay_about_the_open_request_and_the_newest_expired_one(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        self.add_expired(order, gateway, 5, make_request)
        make_request(order, "req_open", age_minutes=9)
        gateway.add("req_open")

        self.assertEqual(self.client.post(check_url(order.pk)).status_code, status.HTTP_200_OK)

        self.assertEqual(gateway.called("retrieve"), ["req_open", "old_1"])

    def test_a_check_asks_about_the_oldest_open_requests_when_there_are_many(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        for age in range(1, 6):
            make_request(order, f"req_{age}", age_minutes=age)
            gateway.add(f"req_{age}")

        self.client.post(check_url(order.pk))

        self.assertEqual(gateway.called("retrieve"), ["req_5", "req_4"])

    def test_pay_now_hands_out_the_oldest_open_request_which_the_check_asks_about(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        for age in range(1, 4):
            make_request(order, f"req_{age}", age_minutes=age)
            gateway.add(f"req_{age}")

        url = self.client.post(pay_url(order.pk)).data["checkout_url"]

        self.assertEqual(url, "https://checkout.example/req_3")
        gateway.pay("req_3")
        gateway.sessions["req_3"] = replace(
            gateway.sessions["req_3"], amount=order.total, currency="SGD", reference=str(order.pk)
        )
        self.assertEqual(self.client.post(check_url(order.pk)).data["status"], Order.Status.PAID)

    def test_an_order_with_ten_hitpay_requests_gets_no_more(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        self.add_expired(order, gateway, 9, make_request)
        self.assertEqual(self.client.post(pay_url(order.pk)).status_code, status.HTTP_201_CREATED)
        order.payments.update(status=Payment.Status.EXPIRED)

        response = self.client.post(pay_url(order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {"detail": TOO_MANY_REQUESTS})
        self.assertEqual(len(gateway.called("create")), 1)

    def test_an_order_at_the_request_limit_is_still_handed_its_open_request(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        self.add_expired(order, gateway, 9, make_request)
        make_request(order, "req_open")
        gateway.add("req_open")

        response = self.client.post(pay_url(order.pk))

        self.assertEqual(response.data, {"checkout_url": "https://checkout.example/req_open"})
        self.assertEqual(gateway.called("create"), [])

    def test_paymongo_sessions_have_no_limit(self):
        gateway = self.use(FakeGateway())
        order = make_order(self.user, [(self.product, 1)])
        self.add_expired(order, gateway, 10, make_payment)

        self.assertEqual(self.client.post(pay_url(order.pk)).status_code, status.HTTP_201_CREATED)

        self.assertEqual(len(gateway.called("create")), 1)

    def test_a_check_still_asks_paymongo_about_every_session(self):
        gateway = self.use(FakeGateway())
        order = make_order(self.user, [(self.product, 1)])
        self.add_expired(order, gateway, 5, make_payment)

        self.client.post(check_url(order.pk))

        self.assertEqual(len(gateway.called("retrieve")), 5)

    def test_the_expiry_job_still_asks_hitpay_about_every_request(self):
        gateway = hitpay()
        order = make_sgd_order(self.user, self.product)
        self.add_expired(order, gateway, 5, make_request)
        long_ago = timezone.now() - timedelta(days=9)
        Order.objects.filter(pk=order.pk).update(created_at=long_ago)
        order.payments.update(created_at=long_ago)

        [(_, outcome)] = expire_unpaid_orders({Payment.Provider.HITPAY: gateway, Payment.Provider.PAYMONGO: None})

        self.assertEqual(outcome, "cancelled")
        self.assertEqual(len(gateway.called("retrieve")), 5)

    def test_repeated_pay_presses_are_throttled_and_leave_the_check_its_own_allowance(self):
        gateway = self.use(hitpay())
        order = make_sgd_order(self.user, self.product)
        for _ in range(10):
            self.assertEqual(self.client.post(pay_url(order.pk)).status_code, status.HTTP_201_CREATED)
        calls = len(gateway.calls)

        self.assertEqual(self.client.post(pay_url(order.pk)).status_code, status.HTTP_429_TOO_MANY_REQUESTS)

        self.assertEqual(len(gateway.calls), calls)
        self.assertEqual(self.client.post(check_url(order.pk)).status_code, status.HTTP_200_OK)
