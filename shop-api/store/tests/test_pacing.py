"""The expiry job's calls to HitPay are spaced out, so they leave room under its limit for shoppers."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from store.management.commands.expire_unpaid_orders import HITPAY_CALL_INTERVAL
from store.models import Order, Payment
from store.pacing import PacedGateway
from store.paymongo import GatewayError, SessionUnclear

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway
from .test_cancel_hitpay import hitpay, make_request, make_sgd_order


class FakeTime:
    """A clock that only moves when told to, or slept on."""

    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class PacedGatewayTests(SimpleTestCase):
    def setUp(self):
        self.time = FakeTime()
        self.inner = hitpay()
        self.inner.add("req_1")
        self.paced = PacedGateway(self.inner, 2, clock=self.time.clock, sleep=self.time.sleep)

    def test_the_first_call_does_not_wait_and_later_ones_do(self):
        self.paced.retrieve_session("req_1")
        self.assertEqual(self.time.slept, [])

        self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [2])

    def test_ending_the_session_just_asked_about_does_not_wait_and_the_next_call_waits_for_both(self):
        self.paced.retrieve_session("req_1")
        self.time.now += 0.5
        self.paced.expire_session("req_1")
        self.assertEqual(self.time.slept, [])

        self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [3.5])
        self.assertEqual([call for call, _ in self.inner.calls], ["retrieve", "expire", "retrieve"])

    def test_a_slow_answer_still_leaves_a_full_wait_after_the_session_is_ended(self):
        self.paced.retrieve_session("req_1")
        self.time.now += 10
        self.paced.expire_session("req_1")
        self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [2])

    def test_ending_any_other_session_waits(self):
        self.inner.add("req_2")
        self.paced.retrieve_session("req_1")
        self.paced.expire_session("req_2")
        self.paced.expire_session("req_1")

        self.assertEqual(self.time.slept, [2, 2])

    def test_ending_a_session_twice_waits_the_second_time(self):
        self.paced.retrieve_session("req_1")
        self.paced.expire_session("req_1")
        self.paced.expire_session("req_1")

        self.assertEqual(self.time.slept, [4])

    def test_ending_a_session_that_was_reported_unclear_does_not_wait(self):
        unclear = SessionUnclear("it holds money", payment_ids=frozenset({"A"}), state=self.inner.sessions["req_1"])
        with mock.patch.object(self.inner, "retrieve_session", side_effect=unclear):
            with self.assertRaises(SessionUnclear):
                self.paced.retrieve_session("req_1")
        self.paced.expire_session("req_1")
        self.assertEqual(self.time.slept, [])

        self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [4])

    def test_ending_a_session_that_gave_no_answer_waits(self):
        self.inner.unreachable.add("req_1")
        with self.assertRaises(GatewayError):
            self.paced.retrieve_session("req_1")
        self.inner.unreachable.clear()
        self.paced.expire_session("req_1")

        self.assertEqual(self.time.slept, [2])

    def test_time_already_passed_counts_toward_the_wait(self):
        self.paced.retrieve_session("req_1")
        self.time.now += 1.5
        self.paced.retrieve_session("req_1")
        self.time.now += 60
        self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [0.5])

    def test_a_failed_call_counts(self):
        self.inner.unreachable.add("req_1")
        for _ in range(2):
            with self.assertRaises(GatewayError):
                self.paced.retrieve_session("req_1")

        self.assertEqual(self.time.slept, [2])


@override_settings(UNPAID_ORDER_HOURS=24)
class PacedJobTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.product = make_product(price="100.00", stock=20)
        self.time = FakeTime()
        self.gateways = {Payment.Provider.HITPAY: hitpay(), Payment.Provider.PAYMONGO: FakeGateway()}

    def overdue(self, order: Order, session_id: str, make, provider: Payment.Provider) -> Order:
        make(order, session_id)
        self.gateways[provider].add(session_id)
        long_ago = timezone.now() - timedelta(hours=30)
        Order.objects.filter(pk=order.pk).update(created_at=long_ago)
        order.payments.update(created_at=long_ago)
        return order

    def run_job(self, *args: str) -> str:
        out = StringIO()
        with (
            mock.patch(
                "store.management.commands.expire_unpaid_orders.get_gateway",
                side_effect=lambda provider, budget: self.gateways[provider],
            ),
            mock.patch(
                "store.management.commands.expire_unpaid_orders.PacedGateway",
                side_effect=lambda gateway, interval: PacedGateway(
                    gateway, interval, clock=self.time.clock, sleep=self.time.sleep
                ),
            ),
        ):
            call_command("expire_unpaid_orders", *args, stdout=out)
        return out.getvalue()

    def test_every_hitpay_call_of_a_run_is_spaced_out(self):
        for number in range(5):
            self.overdue(
                make_sgd_order(self.user, self.product), f"req_{number}", make_request, Payment.Provider.HITPAY
            )

        output = self.run_job()

        self.assertEqual(output.count(": cancelled"), 5)
        self.assertEqual(
            [call for call, _ in self.gateways[Payment.Provider.HITPAY].calls], ["retrieve", "retrieve", "expire"] * 5
        )
        # An order's check, then the question and the delete straight after it, which the next order's check waits for.
        one, two = HITPAY_CALL_INTERVAL, HITPAY_CALL_INTERVAL * 2
        self.assertEqual(self.time.slept, [one, two] * 4 + [one])

    def test_peso_orders_neither_wait_nor_come_after_sgd_ones(self):
        sgd = self.overdue(
            make_sgd_order(self.user, self.product), "req_1", make_request, Payment.Provider.HITPAY
        )
        pesos = [
            self.overdue(
                make_order(self.user, [(self.product, 1)]), f"cs_{number}", make_payment, Payment.Provider.PAYMONGO
            )
            for number in range(2)
        ]

        output = self.run_job()

        positions = [output.index(f"Order #{order.pk} ") for order in [*pesos, sgd]]
        self.assertEqual(positions, sorted(positions))
        # Only between the SGD order's two questions.
        self.assertEqual(self.time.slept, [HITPAY_CALL_INTERVAL])

    def test_a_run_for_one_provider_leaves_the_others_orders_and_gateway_alone(self):
        sgd = self.overdue(
            make_sgd_order(self.user, self.product), "req_1", make_request, Payment.Provider.HITPAY
        )
        peso = self.overdue(
            make_order(self.user, [(self.product, 1)]), "cs_1", make_payment, Payment.Provider.PAYMONGO
        )

        output = self.run_job("--provider", "paymongo")

        sgd.refresh_from_db()
        peso.refresh_from_db()
        self.assertEqual((sgd.status, peso.status), (Order.Status.PENDING, Order.Status.CANCELLED))
        self.assertIn("1 overdue order(s).", output)
        self.assertEqual(self.gateways[Payment.Provider.HITPAY].calls, [])

        self.run_job("--provider", "hitpay")

        sgd.refresh_from_db()
        self.assertEqual(sgd.status, Order.Status.CANCELLED)
