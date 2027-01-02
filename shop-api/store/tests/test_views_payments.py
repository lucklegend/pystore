"""The payment endpoints and PayMongo's webhook, over HTTP, against a fake gateway. Nothing reaches PayMongo."""
import hashlib
import hmac
import json
import time
from datetime import timedelta
from itertools import permutations
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from store.models import Order, Payment
from store.payments import ALREADY_PAID, BELOW_MINIMUM, LIVE_IN_TEST_MODE, NOT_PENDING, PAST_PAY_BY, holds_paid_payment

from .factories import make_address, make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway

SECRET = "whsk_unit_test_secret"
WEBHOOK = "/api/payments/paymongo/webhook/"
UNAVAILABLE = "Payments aren't set up."


def pay_url(order_id: int) -> str:
    return f"/api/orders/{order_id}/pay/"


def check_url(order_id: int) -> str:
    return f"/api/orders/{order_id}/payment/check/"


def cancel_url(order_id: int) -> str:
    return f"/api/orders/{order_id}/cancel/"


def gateway_patch(gateway: FakeGateway | None):
    """Hand both the orders views and the webhook view this gateway, in place of one built from settings."""
    return (
        patch("store.views.get_gateway", return_value=gateway),
        patch("store.payment_views.get_gateway", return_value=gateway),
    )


class PaymentApiTestCase(APITestCase):
    def setUp(self):
        cache.clear()  # throttle history lives in the cache
        self.user = make_user()
        self.order = make_order(self.user, [(make_product(price="10.00"), 3)])  # 30.00
        self.gateway = FakeGateway()
        for patcher in gateway_patch(self.gateway):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client.force_authenticate(self.user)

    def reload(self) -> Order:
        return Order.objects.get(pk=self.order.pk)


class PayEndpointTests(PaymentApiTestCase):
    def test_requires_authentication(self):
        self.client.force_authenticate(None)

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_the_owner_gets_a_created_checkout_url_and_a_recorded_open_session(self):
        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data, {"checkout_url": "https://checkout.example/cs_new1"})
        self.assertEqual(Payment.objects.get(order=self.order).status, Payment.Status.OPEN)

    def test_another_shoppers_order_is_a_404_and_makes_no_session(self):
        self.client.force_authenticate(make_user())

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.gateway.calls, [])

    def test_staff_cannot_pay_for_someone_elses_order(self):
        self.client.force_authenticate(make_user(is_staff=True))

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.gateway.calls, [])

    def test_only_pending_orders_can_be_paid(self):
        for state in (Order.Status.PAID, Order.Status.CANCELLED):
            with self.subTest(state=state):
                order = make_order(self.user, [(make_product(price="10.00"), 3)], status=state)

                response = self.client.post(pay_url(order.pk))

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], NOT_PENDING)
        self.assertEqual(self.gateway.calls, [])

    def test_a_pending_order_holding_a_paid_payment_cannot_be_paid_again(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID)

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], ALREADY_PAID)
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)
        self.assertEqual(self.gateway.calls, [])

    def test_an_order_past_its_deadline_is_refused(self):
        Order.objects.filter(pk=self.order.pk).update(created_at=timezone.now() - timedelta(hours=25))

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], PAST_PAY_BY)
        self.assertEqual(self.gateway.calls, [])

    def test_an_order_just_inside_its_deadline_can_still_be_paid(self):
        Order.objects.filter(pk=self.order.pk).update(created_at=timezone.now() - timedelta(hours=23, minutes=55))

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_an_order_under_the_minimum_is_refused_and_one_at_it_is_not(self):
        small = make_order(self.user, [(make_product(price="19.99"), 1)])
        exact = make_order(self.user, [(make_product(price="20.00"), 1)])

        refused = self.client.post(pay_url(small.pk))
        accepted = self.client.post(pay_url(exact.pk))

        self.assertEqual(refused.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(refused.data["detail"], BELOW_MINIMUM)
        self.assertEqual(BELOW_MINIMUM, "Orders under ₱20.00 can't be paid online.")
        self.assertEqual(accepted.status_code, status.HTTP_201_CREATED)

    def test_a_live_session_under_a_test_key_is_a_400(self):
        make_payment(self.order, "cs_live1", mode=Payment.Mode.LIVE)

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], LIVE_IN_TEST_MODE)
        self.assertEqual(self.gateway.called("create"), [])

    def test_a_double_press_returns_the_saved_url_and_opens_no_second_session(self):
        first = self.client.post(pay_url(self.order.pk))
        second = self.client.post(pay_url(self.order.pk))

        self.assertEqual(second.data["checkout_url"], first.data["checkout_url"])
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)
        self.assertEqual(len(self.gateway.called("create")), 1)

    def test_a_gateway_that_cannot_create_a_session_is_a_503_and_records_nothing(self):
        self.gateway.create_fails = True

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data["detail"], "The payment service didn't respond.")
        self.assertFalse(Payment.objects.filter(order=self.order).exists())

    def test_the_shopper_is_always_sent_back_to_the_storefront_from_settings(self):
        with override_settings(STOREFRONT_URL="https://shop.example"):
            self.client.post(pay_url(self.order.pk), {"success_url": "https://evil.example"}, format="json")

        self.assertEqual(
            self.gateway.checkouts[0].success_url, f"https://shop.example/shop/orders/{self.order.pk}/payment/"
        )


class PaymentOffTests(PaymentApiTestCase):
    def setUp(self):
        super().setUp()
        for patcher in gateway_patch(None):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_paying_is_a_503_that_says_payments_are_not_set_up(self):
        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data["detail"], UNAVAILABLE)
        self.assertFalse(Payment.objects.exists())

    def test_an_order_under_the_minimum_is_placed_and_paying_it_is_the_same_503(self):
        # The review's case: payment off and a cart of 2 x 9.99, which the minimum no longer blocks.
        product = make_product(price="9.99")
        placed = self.client.post(
            "/api/orders/",
            {"items": [{"product": product.pk, "quantity": 2}], "delivery_address": make_address(self.user).pk},
            format="json",
        )
        self.assertEqual(placed.status_code, status.HTTP_201_CREATED)

        response = self.client.post(pay_url(placed.data["id"]))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data["detail"], UNAVAILABLE)

    def test_every_other_refusal_keeps_its_answer_for_an_order_under_the_minimum(self):
        small = [(make_product(price="9.99"), 1)]
        for state, detail in ((Order.Status.PAID, NOT_PENDING), (Order.Status.CANCELLED, NOT_PENDING)):
            with self.subTest(state=state):
                order = make_order(self.user, small, status=state)

                response = self.client.post(pay_url(order.pk))

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], detail)
        late = make_order(self.user, small)
        Order.objects.filter(pk=late.pk).update(created_at=timezone.now() - timedelta(hours=25))
        late_response = self.client.post(pay_url(late.pk))
        self.assertEqual(late_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(late_response.data["detail"], PAST_PAY_BY)
        self.client.force_authenticate(make_user())
        other = self.client.post(pay_url(make_order(self.user, small).pk))
        self.assertEqual(other.status_code, status.HTTP_404_NOT_FOUND)

    def test_checking_an_order_with_no_open_session_still_returns_it(self):
        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Order.Status.PENDING)

    def test_checking_an_order_with_an_open_session_is_a_503(self):
        make_payment(self.order, "cs_a")

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data["detail"], UNAVAILABLE)

    def test_cancelling_an_order_without_a_gateway_still_works(self):
        response = self.client.post(cancel_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)

    def test_the_webhook_is_a_503(self):
        response = self.client.post(WEBHOOK, b"{}", content_type="application/json")

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)


class PaymentCheckEndpointTests(PaymentApiTestCase):
    def test_requires_authentication(self):
        self.client.force_authenticate(None)

        self.assertEqual(self.client.post(check_url(self.order.pk)).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_another_shoppers_order_is_a_404(self):
        self.client.force_authenticate(make_user())

        self.assertEqual(self.client.post(check_url(self.order.pk)).status_code, status.HTTP_404_NOT_FOUND)

    def test_a_paid_session_marks_the_order_paid_and_returns_it(self):
        payment = make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")
        self.gateway.pay("cs_a")

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Order.Status.PAID)
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.method), (Payment.Status.PAID, "gcash"))

    def test_a_second_paid_session_on_a_pending_order_holding_a_paid_payment_is_flagged_and_the_order_stays_pending(self):
        first = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)
        second = make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")
        self.gateway.pay("cs_a")

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Order.Status.PENDING)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((second.status, second.needs_refund), (Payment.Status.PAID, True))
        self.assertEqual((first.status, first.needs_refund), (Payment.Status.PAID, False))

    def test_an_order_under_the_minimum_still_has_its_paid_session_recorded(self):
        small = make_order(self.user, [(make_product(price="9.99"), 1)])
        make_payment(small, "cs_small")
        self.gateway.add("cs_small")
        self.gateway.pay("cs_small")

        response = self.client.post(check_url(small.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Order.Status.PAID)

    def test_a_still_open_session_leaves_the_order_pending(self):
        make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.data["status"], Order.Status.PENDING)
        self.assertEqual(self.gateway.called("retrieve"), ["cs_a"])

    def test_repeating_the_check_changes_nothing_more(self):
        make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")
        self.gateway.pay("cs_a")

        self.client.post(check_url(self.order.pk))
        again = self.client.post(check_url(self.order.pk))

        self.assertEqual(again.status_code, status.HTTP_200_OK)
        self.assertEqual(Payment.objects.filter(order=self.order, needs_refund=True).count(), 0)

    def test_an_unreachable_gateway_is_a_503_and_leaves_the_order_pending(self):
        make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")
        self.gateway.unreachable.add("cs_a")

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_live_session_under_a_test_key_is_refused_with_503(self):
        make_payment(self.order, "cs_live1", mode=Payment.Mode.LIVE)

        response = self.client.post(check_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data["detail"], LIVE_IN_TEST_MODE)
        self.assertEqual(self.gateway.calls, [])


class CancelEndpointPaymentTests(PaymentApiTestCase):
    def test_an_unpaid_live_session_under_a_test_key_refuses_the_cancel_with_400(self):
        make_payment(self.order, "cs_live1", mode=Payment.Mode.LIVE)

        response = self.client.post(cancel_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["detail"], LIVE_IN_TEST_MODE)
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_cancelling_expires_the_open_session_and_cancels_the_order(self):
        make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")

        response = self.client.post(cancel_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.gateway.called("expire"), ["cs_a"])
        self.assertEqual(Payment.objects.get(session_id="cs_a").status, Payment.Status.EXPIRED)

    def test_a_session_paid_in_the_meantime_refuses_the_cancel_and_marks_the_order_paid(self):
        make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")
        self.gateway.pay("cs_a")

        response = self.client.post(cancel_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.reload().status, Order.Status.PAID)


def signed(body: bytes, *, secret: str = SECRET, at: float | None = None, key: str = "te") -> str:
    timestamp = str(int(time.time() if at is None else at))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},{key}={digest}"


def paid_event(session_id: str) -> bytes:
    return json.dumps(
        {"data": {"attributes": {"type": "checkout_session.payment.paid", "data": {"id": session_id}}}}
    ).encode()


@override_settings(PAYMONGO_WEBHOOK_SECRET=SECRET)
class WebhookTests(PaymentApiTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(None)  # a webhook has no user
        self.payment = make_payment(self.order, "cs_a")
        self.gateway.add("cs_a")

    def post(self, body: bytes, header: str | None):
        extra = {} if header is None else {"HTTP_PAYMONGO_SIGNATURE": header}
        return self.client.post(WEBHOOK, body, content_type="application/json", **extra)

    def test_a_signed_paid_event_marks_the_order_paid(self):
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PAID)
        self.assertFalse(self.payment.needs_refund)

    def test_a_paid_event_on_a_pending_order_holding_a_paid_payment_flags_it_and_leaves_the_order_pending(self):
        first = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.payment.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.needs_refund), (Payment.Status.PAID, True))
        self.assertEqual((first.status, first.needs_refund), (Payment.Status.PAID, False))

    def test_replaying_the_same_event_changes_nothing_more(self):
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")
        header = signed(body)

        self.post(body, header)
        paid_at = Payment.objects.get(pk=self.payment.pk).paid_at
        replay = self.post(body, header)

        self.assertEqual(replay.status_code, status.HTTP_200_OK)
        after = Payment.objects.get(pk=self.payment.pk)
        self.assertEqual((after.paid_at, after.needs_refund), (paid_at, False))
        self.assertEqual(self.gateway.called("retrieve"), ["cs_a"])  # the second finds it recorded and asks nothing

    def test_the_status_in_the_payload_is_never_trusted(self):
        # PayMongo still says open, whatever the (validly signed) event claims.
        body = paid_event("cs_a")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_bad_missing_or_stale_signature_is_refused_and_changes_nothing(self):
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")
        cases = {
            "missing": None,
            "empty": "",
            "garbage": "nonsense",
            "wrong secret": signed(body, secret="another"),
            "signed over other bytes": signed(body + b" "),
            "live signature on a test key": signed(body, key="li"),
            "stale": signed(body, at=time.time() - 10 * 60),
            "from the future": signed(body, at=time.time() + 10 * 60),
        }
        for name, header in cases.items():
            with self.subTest(name):
                response = self.post(body, header)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["detail"], "Invalid signature.")
        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.gateway.calls, [])

    def test_no_webhook_secret_configured_refuses_everything(self):
        body = paid_event("cs_a")

        with override_settings(PAYMONGO_WEBHOOK_SECRET=""):
            response = self.post(body, signed(body, secret=""))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_a_live_gateway_takes_the_live_signature(self):
        self.gateway.live = True
        make_payment(self.order, "cs_l", mode=Payment.Mode.LIVE)
        self.gateway.add("cs_l")
        self.gateway.pay("cs_l")
        body = paid_event("cs_l")

        wrong = self.post(body, signed(body, key="te"))
        right = self.post(body, signed(body, key="li"))

        self.assertEqual((wrong.status_code, right.status_code), (400, 200))
        self.assertEqual(self.reload().status, Order.Status.PAID)

    def test_the_webhook_needs_no_csrf_token_or_login(self):
        from rest_framework.test import APIClient

        self.gateway.pay("cs_a")
        body = paid_event("cs_a")
        client = APIClient(enforce_csrf_checks=True)

        response = client.post(
            WEBHOOK, body, content_type="application/json", HTTP_PAYMONGO_SIGNATURE=signed(body)
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_an_unknown_session_id_is_acknowledged_and_changes_nothing(self):
        body = paid_event("cs_not_ours")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.gateway.calls, [])

    def test_other_verified_events_and_unreadable_bodies_are_acknowledged_and_ignored(self):
        bodies = [
            json.dumps({"data": {"attributes": {"type": "payment.failed", "data": {"id": "cs_a"}}}}).encode(),
            b"not json",
            b"[]",
        ]
        for body in bodies:
            with self.subTest(body=body):
                response = self.post(body, signed(body))

                self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_gateway_that_cannot_confirm_is_a_503_so_paymongo_retries(self):
        self.gateway.unreachable.add("cs_a")
        body = paid_event("cs_a")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_payment_on_an_already_cancelled_order_is_recorded_and_flagged_for_refund(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")

        response = self.post(body, signed(body))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.needs_refund), (Payment.Status.PAID, True))

    def test_a_payment_on_an_expired_session_of_a_cancelled_order_is_still_flagged(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)
        Payment.objects.filter(pk=self.payment.pk).update(status=Payment.Status.EXPIRED)
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")

        self.post(body, signed(body))

        self.assertTrue(Payment.objects.get(pk=self.payment.pk).needs_refund)

    def test_a_second_session_paid_on_an_already_paid_order_is_flagged_and_the_first_is_not(self):
        self.gateway.pay("cs_a")
        first = paid_event("cs_a")
        self.post(first, signed(first))
        second = make_payment(self.order, "cs_b")
        self.gateway.add("cs_b")
        self.gateway.pay("cs_b")
        body = paid_event("cs_b")

        self.post(body, signed(body))

        second.refresh_from_db()
        self.assertEqual((second.status, second.needs_refund), (Payment.Status.PAID, True))
        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertFalse(Payment.objects.get(pk=self.payment.pk).needs_refund)

    def test_a_paid_session_closes_the_orders_other_open_session(self):
        make_payment(self.order, "cs_b")
        self.gateway.add("cs_b")
        self.gateway.pay("cs_a")
        body = paid_event("cs_a")

        self.post(body, signed(body))

        self.assertEqual(self.gateway.called("expire"), ["cs_b"])
        self.assertEqual(Payment.objects.get(session_id="cs_b").status, Payment.Status.EXPIRED)


class OrderPaymentFieldTests(PaymentApiTestCase):
    """The order's `payment` field, which shop-web reads to word the return message."""

    def payment_field(self) -> dict | None:
        response = self.client.get(f"/api/orders/{self.order.pk}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()["payment"]

    def test_no_payment_is_null(self):
        self.assertIsNone(self.payment_field())

    def test_shows_the_newest_when_none_is_paid(self):
        make_payment(self.order, "cs_old", status=Payment.Status.EXPIRED, age_minutes=10)
        make_payment(self.order, "cs_new", status=Payment.Status.OPEN)

        self.assertEqual(self.payment_field()["status"], Payment.Status.OPEN)

    def test_shows_the_paid_one_over_a_newer_expired_loser(self):
        # A double press: the oldest session is paid, the newer one was closed as expired. Once the order
        # is cancelled, shop-web promises a refund only if this field says paid.
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, age_minutes=10, paid_at=timezone.now())
        make_payment(self.order, "cs_lost", status=Payment.Status.EXPIRED)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        self.assertEqual(self.payment_field()["status"], Payment.Status.PAID)

    def test_shows_the_reference_and_no_refund_of_a_paid_payment(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, provider_payment_id="pay_123", paid_at=timezone.now())

        field = self.payment_field()

        self.assertEqual(field["provider_payment_id"], "pay_123")
        self.assertIsNone(field["refunded_at"])

    def test_an_unpaid_payment_shows_an_empty_reference_and_no_refund(self):
        make_payment(self.order, "cs_open")

        field = self.payment_field()

        self.assertEqual(field["provider_payment_id"], "")
        self.assertIsNone(field["refunded_at"])

    def test_exposes_only_the_whitelisted_fields(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, needs_refund=True, paid_at=timezone.now())

        self.assertEqual(set(self.payment_field()), {"status", "method", "paid_at", "provider_payment_id", "needs_refund", "refunded_at"})

    def test_shows_the_unflagged_paid_payment_over_a_newer_flagged_one(self):
        make_payment(self.order, "cs_first", status=Payment.Status.PAID, age_minutes=10, provider_payment_id="pay_first")
        make_payment(self.order, "cs_second", status=Payment.Status.PAID, needs_refund=True, provider_payment_id="pay_second")

        self.assertEqual(self.payment_field()["provider_payment_id"], "pay_first")

    def test_shows_an_unrefunded_paid_payment_over_a_refunded_one(self):
        make_payment(
            self.order, "cs_old", status=Payment.Status.PAID, age_minutes=10, provider_payment_id="pay_old",
            refunded_at=timezone.now(),
        )
        make_payment(self.order, "cs_new", status=Payment.Status.PAID, age_minutes=20, provider_payment_id="pay_new")

        self.assertEqual(self.payment_field()["provider_payment_id"], "pay_new")

    def test_a_pending_order_shows_a_newer_open_session_over_its_refunded_payment(self):
        make_payment(self.order, "cs_refunded", status=Payment.Status.PAID, age_minutes=10, refunded_at=timezone.now())
        make_payment(self.order, "cs_open", status=Payment.Status.OPEN)

        field = self.payment_field()

        self.assertEqual(field["status"], Payment.Status.OPEN)
        self.assertIsNone(field["refunded_at"])

    def test_a_pending_order_shows_the_refunded_payment_over_a_newer_expired_session(self):
        make_payment(self.order, "cs_refunded", status=Payment.Status.PAID, age_minutes=10, refunded_at=timezone.now())
        make_payment(self.order, "cs_expired", status=Payment.Status.EXPIRED)

        field = self.payment_field()

        self.assertEqual(field["status"], Payment.Status.PAID)
        self.assertIsNotNone(field["refunded_at"])

    def test_a_cancelled_order_shows_the_refunded_payment_over_a_newer_open_session(self):
        make_payment(self.order, "cs_refunded", status=Payment.Status.PAID, age_minutes=10, refunded_at=timezone.now())
        make_payment(self.order, "cs_open", status=Payment.Status.OPEN)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        field = self.payment_field()

        self.assertEqual(field["status"], Payment.Status.PAID)
        self.assertIsNotNone(field["refunded_at"])

    def test_another_shoppers_order_is_a_404_and_shows_no_payment(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, provider_payment_id="pay_123")
        self.client.force_authenticate(make_user())

        response = self.client.get(f"/api/orders/{self.order.pk}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn("pay_123", response.content.decode())

    def test_pay_is_allowed_on_a_pending_order_whose_only_paid_payment_is_refunded(self):
        make_payment(self.order, "cs_refunded", status=Payment.Status.PAID, refunded_at=timezone.now())

        response = self.client.post(pay_url(self.order.pk))

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data, {"checkout_url": "https://checkout.example/cs_new1"})

    def test_a_pending_order_shows_its_unrefunded_paid_payment_over_a_newer_open_session(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, age_minutes=10, provider_payment_id="pay_paid")
        make_payment(self.order, "cs_open", status=Payment.Status.OPEN)

        self.assertEqual(self.payment_field()["provider_payment_id"], "pay_paid")

    def test_a_flagged_unrefunded_payment_still_beats_a_newer_open_session_and_a_refunded_payment(self):
        make_payment(
            self.order, "cs_refunded", status=Payment.Status.PAID, age_minutes=20, refunded_at=timezone.now(),
            provider_payment_id="pay_refunded",
        )
        make_payment(
            self.order, "cs_flagged", status=Payment.Status.PAID, age_minutes=10, needs_refund=True,
            provider_payment_id="pay_flagged",
        )
        make_payment(self.order, "cs_open", status=Payment.Status.OPEN)

        self.assertEqual(self.payment_field()["provider_payment_id"], "pay_flagged")

    def test_the_order_shows_a_paid_unrefunded_payment_exactly_when_the_server_holds_one(self):
        """shop-web offers Pay from the one payment shown, so it must agree with holds_paid_payment in every mix."""
        kinds = {
            "paid": {"status": Payment.Status.PAID},
            "flagged": {"status": Payment.Status.PAID, "needs_refund": True},
            "refunded": {"status": Payment.Status.PAID, "refunded_at": timezone.now()},
            "open": {"status": Payment.Status.OPEN},
            "expired": {"status": Payment.Status.EXPIRED},
        }
        for order_status in (Order.Status.PENDING, Order.Status.CANCELLED):
            for count in (1, 2, 3):
                for mix in permutations(kinds, count):
                    with self.subTest(order=order_status, payments=mix):
                        order = make_order(self.user, [(make_product(), 1)], status=order_status)
                        for position, kind in enumerate(mix):
                            make_payment(order, f"cs_{order.pk}_{position}", age_minutes=10 * (count - position), **kinds[kind])

                        shown = self.client.get(f"/api/orders/{order.pk}/").json()["payment"]

                        shows_money_held = shown["status"] == Payment.Status.PAID and shown["refunded_at"] is None
                        self.assertEqual(shows_money_held, holds_paid_payment(order.pk))
