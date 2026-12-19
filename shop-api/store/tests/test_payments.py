"""Starting, checking and closing payments, against a fake gateway. Nothing here reaches PayMongo."""
from datetime import timedelta

from django.conf import settings
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from store.models import Order, Payment
from store.payments import (
    ALREADY_PAID,
    BELOW_MINIMUM,
    LIVE_IN_TEST_MODE,
    NOT_PENDING,
    PAST_PAY_BY,
    PaymentUnavailable,
    check_payment,
    confirm_session,
    holds_paid_payment,
    mark_paid,
    mark_refunded,
    sessions_to_check,
    start_payment,
)
from store.services import OrderHoldsPayment, cancel_order

from .factories import make_order, make_payment, make_product, make_user
from .fake_gateway import FakeGateway


class PaymentTestCase(TestCase):
    def setUp(self):
        self.user = make_user()
        self.product = make_product(price="10.00")
        # 3 x 10.00 = 30.00, over PayMongo's minimum.
        self.order = make_order(self.user, [(self.product, 3)])
        self.gateway = FakeGateway()

    def reload(self) -> Order:
        return Order.objects.get(pk=self.order.pk)

    def statuses(self) -> dict[str, str]:
        return dict(Payment.objects.filter(order=self.order).values_list("session_id", "status"))

    def detail(self, caught) -> str:
        return str(caught.exception.detail["detail"])


class StartPaymentTests(PaymentTestCase):
    def test_makes_a_session_for_the_order_and_returns_its_checkout_url(self):
        url = start_payment(self.order, self.user, self.gateway)

        payment = Payment.objects.get(order=self.order)
        self.assertEqual(url, "https://checkout.example/cs_new1")
        self.assertEqual(
            (payment.session_id, payment.status, payment.mode, str(payment.amount), payment.currency, payment.checkout_url),
            ("cs_new1", "open", "test", "30.00", "PHP", url),
        )

    def test_the_checkout_carries_the_orders_lines_and_returns_to_the_storefront_from_settings(self):
        start_payment(self.order, self.user, self.gateway)

        checkout = self.gateway.checkouts[0]
        self.assertEqual(checkout.reference, str(self.order.pk))
        self.assertEqual([(i.name, i.quantity, str(i.amount)) for i in checkout.line_items], [(self.product.name, 3, "10.00")])
        self.assertEqual(checkout.success_url, f"{settings.STOREFRONT_URL}/shop/orders/{self.order.pk}/payment/")
        self.assertEqual(checkout.cancel_url, checkout.success_url + "?from=cancel")

    def test_another_users_order_is_a_404_even_for_staff(self):
        staff = make_user(is_staff=True)

        for who in (make_user(), staff):
            with self.subTest(user=who.username), self.assertRaises(NotFound):
                start_payment(self.order, who, self.gateway)
        self.assertEqual(self.gateway.calls, [])

    def test_only_a_pending_order_can_be_paid(self):
        for status in (Order.Status.PAID, Order.Status.SHIPPED, Order.Status.CANCELLED):
            with self.subTest(status=status):
                Order.objects.filter(pk=self.order.pk).update(status=status)

                with self.assertRaises(ValidationError) as caught:
                    start_payment(self.reload(), self.user, self.gateway)

                self.assertEqual(self.detail(caught), NOT_PENDING)
        self.assertEqual(self.gateway.calls, [])

    def test_an_order_past_its_time_to_pay_is_refused(self):
        late = timezone.now() - timedelta(hours=settings.UNPAID_ORDER_HOURS, seconds=1)
        Order.objects.filter(pk=self.order.pk).update(created_at=late)

        with self.assertRaises(ValidationError) as caught:
            start_payment(self.reload(), self.user, self.gateway)

        self.assertEqual(self.detail(caught), PAST_PAY_BY)
        self.assertEqual(self.gateway.calls, [])

    def test_an_order_under_the_minimum_is_refused(self):
        small = make_order(self.user, [(make_product(price="19.99"), 1)])

        with self.assertRaises(ValidationError) as caught:
            start_payment(small, self.user, self.gateway)

        self.assertEqual(self.detail(caught), BELOW_MINIMUM)

    def test_with_no_gateway_payment_is_unavailable(self):
        with self.assertRaises(PaymentUnavailable):
            start_payment(self.order, self.user, None)

    def test_with_no_gateway_an_order_under_the_minimum_is_unavailable_too(self):
        # The minimum is PayMongo's, so with payment off it isn't the reason an order can't be paid.
        small = make_order(self.user, [(make_product(price="9.99"), 2)])

        with self.assertRaises(PaymentUnavailable):
            start_payment(small, self.user, None)

    def test_a_failed_create_is_a_503_and_leaves_nothing_recorded(self):
        self.gateway.create_fails = True

        with self.assertRaises(PaymentUnavailable) as caught:
            start_payment(self.order, self.user, self.gateway)

        self.assertEqual(caught.exception.detail, "The payment service didn't respond.")
        self.assertEqual(Payment.objects.count(), 0)

    def test_an_open_session_is_offered_again_not_replaced(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")

        url = start_payment(self.order, self.user, self.gateway)

        self.assertEqual(url, "https://checkout.example/cs_1")
        self.assertEqual(self.gateway.called("create"), [])

    def test_a_session_that_expired_at_the_gateway_is_recorded_and_replaced(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1", "expired")

        url = start_payment(self.order, self.user, self.gateway)

        self.assertEqual(url, "https://checkout.example/cs_new1")
        self.assertEqual(self.statuses(), {"cs_1": "expired", "cs_new1": "open"})

    def test_a_session_found_paid_marks_the_order_paid_and_refuses_a_second_payment(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1", "paid", method="card", payment_id="pay_1")

        with self.assertRaises(ValidationError) as caught:
            start_payment(self.order, self.user, self.gateway)

        self.assertEqual(self.detail(caught), NOT_PENDING)
        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual(self.gateway.called("create"), [])

    def test_a_live_session_is_not_replaced_by_a_test_key(self):
        make_payment(self.order, "cs_live", mode="live")

        with self.assertRaises(ValidationError) as caught:
            start_payment(self.order, self.user, self.gateway)

        self.assertEqual(self.detail(caught), LIVE_IN_TEST_MODE)
        self.assertEqual(self.gateway.calls, [])

    def test_a_live_key_passes_a_test_session_by_and_makes_a_live_one(self):
        make_payment(self.order, "cs_test", mode="test")

        start_payment(self.order, self.user, FakeGateway(live=True))

        self.assertEqual(self.statuses(), {"cs_test": "expired", "cs_new1": "open"})
        self.assertEqual(Payment.objects.get(session_id="cs_new1").mode, "live")


class RacingPressTests(PaymentTestCase):
    """Repeated quick Pay presses (CR-API-8, CR-API-9, CR-API-11): one session wins, the rest are closed."""

    def press_while_another_wins(self, *rivals: tuple[str, int]) -> str:
        def rivals_arrive() -> None:
            for session_id, age in rivals:
                make_payment(self.order, session_id, age_minutes=age)
                self.gateway.add(session_id)

        self.gateway.during_create = rivals_arrive
        return start_payment(self.order, self.user, self.gateway)

    def test_the_press_that_lost_closes_its_own_session_and_returns_the_winners(self):
        url = self.press_while_another_wins(("cs_winner", 5))

        self.assertEqual(url, "https://checkout.example/cs_winner")
        self.assertEqual(self.statuses(), {"cs_winner": "open", "cs_new1": "expired"})
        self.assertEqual(self.gateway.called("expire"), ["cs_new1"])

    def test_with_several_open_the_oldest_is_the_one_returned(self):
        # The newer one is a second press's session that is being closed at this moment.
        url = self.press_while_another_wins(("cs_oldest", 10), ("cs_dying", 1))

        self.assertEqual(url, "https://checkout.example/cs_oldest")

    def test_the_loser_is_recorded_even_when_it_cannot_be_closed(self):
        self.gateway.cannot_expire.add("cs_new1")

        url = self.press_while_another_wins(("cs_winner", 5))

        self.assertEqual(url, "https://checkout.example/cs_winner")
        self.assertEqual(self.statuses(), {"cs_winner": "open", "cs_new1": "open"})

    def test_paying_the_winner_closes_a_leftover_open_session(self):
        self.gateway.cannot_expire.add("cs_new1")
        self.press_while_another_wins(("cs_winner", 5))
        self.gateway.cannot_expire.clear()
        self.gateway.pay("cs_winner")

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual(self.statuses(), {"cs_winner": "paid", "cs_new1": "expired"})
        self.assertEqual(self.gateway.sessions["cs_new1"].status, "expired")

    def test_money_arriving_on_a_leftover_after_the_order_is_paid_is_flagged_for_refund(self):
        make_payment(self.order, "cs_first", age_minutes=5)
        make_payment(self.order, "cs_second")
        self.gateway.add("cs_first")
        self.gateway.add("cs_second")
        self.gateway.cannot_expire.add("cs_second")
        self.gateway.pay("cs_first")
        check_payment(self.order, self.gateway)
        self.gateway.pay("cs_second")

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual(
            list(Payment.objects.filter(order=self.order).order_by("created_at").values_list("session_id", "status", "needs_refund")),
            [("cs_first", "paid", False), ("cs_second", "paid", True)],
        )

    def test_an_order_cancelled_during_the_create_is_refused_and_the_new_session_closed(self):
        self.gateway.during_create = lambda: Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        with self.assertRaises(ValidationError) as caught:
            start_payment(self.order, self.user, self.gateway)

        self.assertEqual(self.detail(caught), NOT_PENDING)
        self.assertEqual(self.statuses(), {"cs_new1": "expired"})
        self.assertEqual(self.gateway.sessions["cs_new1"].status, "expired")


class NoGatewayCallInsideATransactionTests(TransactionTestCase):
    """CR-API-9: on SQLite a transaction holds the lock for every write in the shop, so no PayMongo call runs inside one."""

    def test_start_check_and_cancel_make_every_gateway_call_outside_a_transaction(self):
        user = make_user()
        order = make_order(user, [(make_product(price="10.00"), 3)])
        gateway = FakeGateway()

        start_payment(order, user, gateway)
        make_payment(order, "cs_extra", age_minutes=1)
        gateway.add("cs_extra")
        check_payment(order, gateway)
        start_payment(order, user, gateway)

        def pay_pressed_during_the_cancel() -> None:
            make_payment(order, "cs_late")
            gateway.add("cs_late")

        gateway.during_expire = pay_pressed_during_the_cancel
        cancel_order(order, gateway)

        self.assertIn("cs_late", gateway.called("expire"))
        self.assertGreaterEqual(len(gateway.calls), 5)
        self.assertEqual(gateway.in_transaction, [False] * len(gateway.calls))

    def test_a_session_made_as_a_paid_payment_lands_is_closed_outside_a_transaction(self):
        user = make_user()
        order = make_order(user, [(make_product(price="10.00"), 3)])
        make_payment(order, "cs_old", status="expired", age_minutes=5)
        gateway = FakeGateway()
        gateway.during_create = lambda: Payment.objects.filter(session_id="cs_old").update(status=Payment.Status.PAID)

        with self.assertRaises(ValidationError):
            start_payment(order, user, gateway)

        self.assertEqual(gateway.called("expire"), ["cs_new1"])
        self.assertEqual(gateway.in_transaction, [False] * len(gateway.calls))

    def test_the_fake_does_see_a_surrounding_transaction(self):
        from django.db import transaction

        gateway = FakeGateway()
        gateway.add("cs_1")

        with transaction.atomic():
            gateway.retrieve_session("cs_1")

        self.assertEqual(gateway.in_transaction, [True])


class CheckPaymentTests(PaymentTestCase):
    def test_a_paid_session_marks_the_order_paid_and_records_how(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1", "card")

        check_payment(self.order, self.gateway)

        payment = Payment.objects.get(session_id="cs_1")
        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual((payment.status, payment.method, payment.provider_payment_id), ("paid", "card", "pay_cs_1"))
        self.assertIsNotNone(payment.paid_at)
        self.assertFalse(payment.needs_refund)

    def test_asking_again_changes_nothing(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1")
        check_payment(self.order, self.gateway)
        first = Payment.objects.get(session_id="cs_1").paid_at

        check_payment(self.order, self.gateway)

        self.assertEqual(Payment.objects.get(session_id="cs_1").paid_at, first)
        self.assertEqual(self.gateway.called("retrieve"), ["cs_1"])

    def test_a_session_expired_at_the_gateway_is_recorded_and_the_order_stays_pending(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1", "expired")

        check_payment(self.order, self.gateway)

        self.assertEqual(self.statuses(), {"cs_1": "expired"})
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_money_taken_on_an_order_cancelled_meanwhile_is_kept_and_flagged_for_refund(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1")
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        check_payment(self.order, self.gateway)

        payment = Payment.objects.get(session_id="cs_1")
        self.assertEqual((payment.status, payment.needs_refund), ("paid", True))
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)

    def test_a_session_recorded_expired_is_asked_about_too_so_money_on_it_is_not_dropped(self):
        make_payment(self.order, "cs_1", status="expired")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1")

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PAID)

    def test_with_no_gateway_an_open_session_is_unavailable_but_nothing_open_is_quiet(self):
        check_payment(self.order, None)
        make_payment(self.order, "cs_old", status="expired")
        check_payment(self.order, None)
        make_payment(self.order, "cs_1")

        with self.assertRaises(PaymentUnavailable):
            check_payment(self.order, None)

    def test_an_unreachable_session_is_a_503_and_changes_nothing(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.unreachable.add("cs_1")

        with self.assertRaises(PaymentUnavailable):
            check_payment(self.order, self.gateway)

        self.assertEqual(self.statuses(), {"cs_1": "open"})


class CheckOrderTests(PaymentTestCase):
    """N11: open sessions are asked about first, oldest first, then the expired ones."""

    def make_three(self) -> None:
        make_payment(self.order, "cs_expired", status="expired", age_minutes=30)
        make_payment(self.order, "cs_open_new", age_minutes=5)
        make_payment(self.order, "cs_open_old", age_minutes=20)
        for session_id in ("cs_expired", "cs_open_new", "cs_open_old"):
            self.gateway.add(session_id, "expired" if session_id == "cs_expired" else "open")

    def test_sessions_to_check_puts_open_first_oldest_first_then_expired(self):
        self.make_three()

        ordered = [payment.session_id for payment in sessions_to_check(Payment.objects.filter(order=self.order))]

        self.assertEqual(ordered, ["cs_open_old", "cs_open_new", "cs_expired"])

    def test_check_payment_asks_in_that_order(self):
        self.make_three()

        check_payment(self.order, self.gateway)

        self.assertEqual(self.gateway.called("retrieve"), ["cs_open_old", "cs_open_new", "cs_expired"])

    def test_once_the_order_is_recorded_paid_a_failed_check_of_the_rest_returns_quietly(self):
        self.make_three()
        self.gateway.pay("cs_open_old")
        self.gateway.unreachable.update({"cs_open_new", "cs_expired"})

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual(self.statuses()["cs_open_old"], "paid")

    def test_a_failed_check_is_still_a_503_while_the_order_is_unpaid(self):
        self.make_three()
        self.gateway.unreachable.add("cs_expired")

        with self.assertRaises(PaymentUnavailable):
            check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PENDING)


class KeyModeTests(PaymentTestCase):
    def test_a_live_key_passes_test_sessions_by(self):
        make_payment(self.order, "cs_test", mode="test")
        live = FakeGateway(live=True)

        check_payment(self.order, live)

        self.assertEqual(live.calls, [])
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_test_key_records_what_it_can_see_then_refuses_for_an_unpaid_live_session(self):
        make_payment(self.order, "cs_test", mode="test")
        make_payment(self.order, "cs_live", mode="live")
        self.gateway.add("cs_test", "expired")

        with self.assertRaises(PaymentUnavailable) as caught:
            check_payment(self.order, self.gateway)

        self.assertEqual(caught.exception.detail, LIVE_IN_TEST_MODE)
        self.assertEqual(self.gateway.called("retrieve"), ["cs_test"])
        self.assertEqual(self.statuses()["cs_test"], "expired")

    def test_a_paid_live_session_does_not_block_a_test_key(self):
        make_payment(self.order, "cs_live", mode="live", status="paid")

        check_payment(self.order, self.gateway)


class ConfirmSessionTests(PaymentTestCase):
    def test_a_session_that_is_not_ours_is_ignored(self):
        confirm_session("cs_stranger", self.gateway)

        self.assertEqual(self.gateway.calls, [])

    def test_a_session_already_recorded_paid_is_not_asked_about(self):
        make_payment(self.order, "cs_1", status="paid")

        confirm_session("cs_1", self.gateway)

        self.assertEqual(self.gateway.calls, [])

    def test_a_paid_notice_is_confirmed_with_the_gateway_not_believed(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")  # still open at PayMongo, whatever the notice claims

        confirm_session("cs_1", self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.gateway.called("retrieve"), ["cs_1"])

    def test_an_expired_session_that_took_money_is_recorded(self):
        make_payment(self.order, "cs_1", status="expired")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1")

        confirm_session("cs_1", self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PAID)


class CancelWithPaymentsTests(PaymentTestCase):
    def test_cancelling_expires_the_open_sessions_first(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")

        cancel_order(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        self.assertEqual(self.statuses(), {"cs_1": "expired"})
        self.assertEqual(self.gateway.sessions["cs_1"].status, "expired")

    def test_an_order_found_paid_while_cancelling_is_paid_and_the_cancel_refused(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.pay("cs_1")

        with self.assertRaises(ValidationError) as caught:
            cancel_order(self.order, self.gateway)

        self.assertEqual(self.detail(caught), "This order has just been paid and can't be cancelled.")
        self.assertEqual(self.reload().status, Order.Status.PAID)

    def test_a_test_key_refuses_to_cancel_an_order_with_an_unpaid_live_session(self):
        make_payment(self.order, "cs_live", mode="live")

        with self.assertRaises(ValidationError) as caught:
            cancel_order(self.order, self.gateway)

        self.assertEqual(self.detail(caught), LIVE_IN_TEST_MODE)
        self.assertEqual(self.reload().status, Order.Status.PENDING)

    def test_a_session_that_cannot_be_closed_stays_open_and_the_cancel_goes_through(self):
        make_payment(self.order, "cs_1")
        self.gateway.add("cs_1")
        self.gateway.unreachable.add("cs_1")

        cancel_order(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        self.assertEqual(self.statuses(), {"cs_1": "open"})

    def test_with_no_gateway_the_cancel_still_works(self):
        make_payment(self.order, "cs_1")

        cancel_order(self.order, None)

        self.assertEqual(self.reload().status, Order.Status.CANCELLED)

    def test_a_session_started_while_the_cancel_was_expiring_is_closed_too(self):
        # API CR-3: Pay in another tab, pressed while Cancel's expire of cs_old is on the wire.
        make_payment(self.order, "cs_old")
        self.gateway.add("cs_old", status="expired")
        urls = []
        self.gateway.during_expire = lambda: urls.append(start_payment(self.order, self.user, self.gateway))

        cancel_order(self.order, self.gateway)

        self.assertEqual(urls, ["https://checkout.example/cs_new1"])
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        self.assertEqual(self.statuses(), {"cs_old": "expired", "cs_new1": "expired"})
        self.assertEqual(self.gateway.sessions["cs_new1"].status, "expired")

    def test_a_session_paid_while_the_cancel_was_expiring_is_flagged_for_refund_and_the_cancel_stands(self):
        make_payment(self.order, "cs_old")
        self.gateway.add("cs_old", status="expired")

        def pay_in_another_tab() -> None:
            start_payment(self.order, self.user, self.gateway)
            self.gateway.pay("cs_new1")

        self.gateway.during_expire = pay_in_another_tab

        cancel_order(self.order, self.gateway)

        payment = Payment.objects.get(session_id="cs_new1")
        self.product.refresh_from_db()
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        self.assertEqual((payment.status, payment.needs_refund), ("paid", True))
        # make_order reserved nothing, so 10 in stock plus the 3 returned once.
        self.assertEqual(self.product.stock, 13)

    def test_a_pending_order_holding_a_paid_payment_is_refused_and_left_as_it_is(self):
        # API CR-1: an order put back to pending by hand after it was paid, under either key or none.
        keys = {"test": FakeGateway(), "live": FakeGateway(live=True), "none": None}
        for key, gateway in keys.items():
            with self.subTest(key=key):
                product = make_product(price="10.00")
                order = make_order(self.user, [(product, 3)])
                make_payment(order, f"cs_paid_{key}", mode="live" if key == "live" else "test", status="paid")

                with self.assertRaises(OrderHoldsPayment) as caught:
                    cancel_order(order, gateway)

                payment = Payment.objects.get(order=order)
                product.refresh_from_db()
                self.assertEqual(caught.exception.status_code, 400)
                self.assertEqual(self.detail(caught), "This order has been paid and can't be cancelled.")
                self.assertEqual(Order.objects.get(pk=order.pk).status, Order.Status.PENDING)
                self.assertEqual(product.stock, 10)
                self.assertEqual((payment.status, payment.needs_refund), ("paid", False))


class PendingOrderHoldingAPaidPaymentTests(PaymentTestCase):
    """0012: an order put back to pending by hand after it was paid can't be paid again, and money that still
    reaches it is flagged for a refund, leaving the order pending for staff."""

    def setUp(self):
        super().setUp()
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID, age_minutes=10)

    def refunds(self) -> list[tuple[str, str, bool]]:
        payments = Payment.objects.filter(order=self.order).order_by("created_at", "pk")
        return list(payments.values_list("session_id", "status", "needs_refund"))

    def test_pay_is_refused_under_any_key_before_the_gateway_is_called(self):
        keys = {"test": FakeGateway(), "live": FakeGateway(live=True), "none": None}
        for key, gateway in keys.items():
            with self.subTest(key=key):
                order = make_order(self.user, [(make_product(price="10.00"), 3)])
                make_payment(order, f"cs_paid_{key}", mode="live" if key == "live" else "test", status="paid")

                with self.assertRaises(ValidationError) as caught:
                    start_payment(order, self.user, gateway)

                self.assertEqual(self.detail(caught), ALREADY_PAID)
                self.assertEqual(Order.objects.get(pk=order.pk).status, Order.Status.PENDING)
                self.assertEqual(
                    list(Payment.objects.filter(order=order).values_list("session_id", "status", "needs_refund")),
                    [(f"cs_paid_{key}", "paid", False)],
                )
                if gateway is not None:
                    self.assertEqual(gateway.calls, [])

    def test_the_refusal_wins_over_a_past_pay_by_and_the_minimum(self):
        late = timezone.now() - timedelta(hours=settings.UNPAID_ORDER_HOURS, seconds=1)
        Order.objects.filter(pk=self.order.pk).update(created_at=late)
        small = make_order(self.user, [(make_product(price="19.99"), 1)])
        make_payment(small, "cs_small_paid", status=Payment.Status.PAID)

        for name, order in (("past pay_by", self.reload()), ("under the minimum", small)):
            with self.subTest(name):
                with self.assertRaises(ValidationError) as caught:
                    start_payment(order, self.user, self.gateway)

                self.assertEqual(self.detail(caught), ALREADY_PAID)
        self.assertEqual(self.gateway.calls, [])

    def test_a_paid_payment_recorded_during_the_create_refuses_and_closes_the_new_session(self):
        other = make_order(self.user, [(make_product(price="10.00"), 3)])
        make_payment(other, "cs_old", status=Payment.Status.EXPIRED, age_minutes=5)
        self.gateway.during_create = lambda: Payment.objects.filter(session_id="cs_old").update(
            status=Payment.Status.PAID
        )

        with self.assertRaises(ValidationError) as caught:
            start_payment(other, self.user, self.gateway)

        self.assertEqual(self.detail(caught), ALREADY_PAID)
        self.assertEqual(Order.objects.get(pk=other.pk).status, Order.Status.PENDING)
        self.assertEqual(
            dict(Payment.objects.filter(order=other).values_list("session_id", "status")),
            {"cs_old": "paid", "cs_new1": "expired"},
        )
        self.assertEqual(self.gateway.called("expire"), ["cs_new1"])
        self.assertEqual(self.gateway.sessions["cs_new1"].status, "expired")

    def test_money_found_by_a_check_is_flagged_and_the_order_stays_pending(self):
        make_payment(self.order, "cs_open", age_minutes=5)
        self.gateway.add("cs_open")
        self.gateway.pay("cs_open")

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.refunds(), [("cs_paid", "paid", False), ("cs_open", "paid", True)])

    def test_money_confirmed_by_the_webhook_is_flagged_and_the_order_stays_pending(self):
        make_payment(self.order, "cs_open", age_minutes=5)
        self.gateway.add("cs_open")
        self.gateway.pay("cs_open")

        confirm_session("cs_open", self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.refunds(), [("cs_paid", "paid", False), ("cs_open", "paid", True)])

    def test_two_sessions_paid_at_once_are_both_flagged(self):
        make_payment(self.order, "cs_first", age_minutes=5)
        make_payment(self.order, "cs_second", age_minutes=1)
        for session_id in ("cs_first", "cs_second"):
            self.gateway.add(session_id)
            self.gateway.pay(session_id)

        check_payment(self.order, self.gateway)

        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(
            self.refunds(),
            [("cs_paid", "paid", False), ("cs_first", "paid", True), ("cs_second", "paid", True)],
        )

    def test_recording_the_flagged_payment_again_changes_nothing(self):
        # A webhook and a return check that both read the payment before either recorded it.
        payment = make_payment(self.order, "cs_open", age_minutes=5)
        self.gateway.add("cs_open")
        self.gateway.pay("cs_open")
        check_payment(self.order, self.gateway)
        first = Payment.objects.get(session_id="cs_open").paid_at

        self.assertFalse(mark_paid(payment, self.gateway.sessions["cs_open"]))

        self.assertEqual(Payment.objects.get(session_id="cs_open").paid_at, first)
        self.assertEqual(self.reload().status, Order.Status.PENDING)
        self.assertEqual(self.refunds(), [("cs_paid", "paid", False), ("cs_open", "paid", True)])


class RefundedPaymentTests(PaymentTestCase):
    """0010: a payment staff recorded as refunded no longer counts as money held for the order, and stays paid."""

    def setUp(self):
        super().setUp()
        self.refunded_at = timezone.now() - timedelta(days=1)
        self.refunded = make_payment(
            self.order, "cs_refunded", status=Payment.Status.PAID, age_minutes=10, refunded_at=self.refunded_at
        )

    def payment(self, session_id: str) -> Payment:
        return Payment.objects.get(session_id=session_id)

    def test_a_refunded_payment_is_not_held_but_an_unrefunded_one_is(self):
        self.assertFalse(holds_paid_payment(self.order.pk))

        make_payment(self.order, "cs_paid", status=Payment.Status.PAID)

        self.assertTrue(holds_paid_payment(self.order.pk))

    def test_pay_makes_a_new_session_once_the_only_paid_payment_is_refunded(self):
        url = start_payment(self.order, self.user, self.gateway)

        self.assertEqual(url, "https://checkout.example/cs_new1")
        self.assertEqual(self.statuses(), {"cs_refunded": "paid", "cs_new1": "open"})

    def test_pay_is_still_refused_while_a_second_paid_payment_is_unrefunded(self):
        make_payment(self.order, "cs_paid", status=Payment.Status.PAID)

        with self.assertRaises(ValidationError) as caught:
            start_payment(self.order, self.user, self.gateway)

        self.assertEqual(self.detail(caught), ALREADY_PAID)
        self.assertEqual(self.gateway.calls, [])

    def test_a_new_payment_marks_the_order_paid_and_is_not_flagged(self):
        make_payment(self.order, "cs_open", age_minutes=5)
        self.gateway.add("cs_open")
        self.gateway.pay("cs_open")

        check_payment(self.order, self.gateway)

        payment = self.payment("cs_open")
        self.assertEqual(self.reload().status, Order.Status.PAID)
        self.assertEqual((payment.status, payment.needs_refund), ("paid", False))

    def test_cancelling_returns_the_stock_rather_than_refusing(self):
        cancel_order(self.order, self.gateway)

        refunded = self.payment("cs_refunded")
        self.product.refresh_from_db()
        self.assertEqual(self.reload().status, Order.Status.CANCELLED)
        # make_order reserved nothing, so 10 in stock plus the 3 returned.
        self.assertEqual(self.product.stock, 13)
        self.assertEqual((refunded.status, refunded.refunded_at, refunded.needs_refund), ("paid", self.refunded_at, False))

    def test_a_webhook_for_the_refunded_session_is_not_asked_about_and_changes_nothing(self):
        # PayMongo still reports a refunded payment's session paid.
        self.gateway.add("cs_refunded", "paid", method="gcash", payment_id="pay_cs_refunded")

        confirm_session("cs_refunded", self.gateway)

        refunded = self.payment("cs_refunded")
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual((refunded.status, refunded.refunded_at, refunded.needs_refund), ("paid", self.refunded_at, False))

    def test_mark_refunded_marks_paid_unrefunded_payments_and_clears_their_flag(self):
        other = make_order(self.user, [(self.product, 3)], status=Order.Status.CANCELLED)
        flagged = make_payment(other, "cs_flagged", status=Payment.Status.PAID, needs_refund=True)
        unflagged = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)

        mark_refunded([flagged.pk, unflagged.pk])

        for session_id in ("cs_flagged", "cs_paid"):
            with self.subTest(session_id):
                payment = self.payment(session_id)
                self.assertIsNotNone(payment.refunded_at)
                self.assertEqual((payment.status, payment.needs_refund), ("paid", False))

    def test_mark_refunded_skips_open_expired_and_already_refunded_payments(self):
        still_open = make_payment(self.order, "cs_open")
        expired = make_payment(self.order, "cs_expired", status=Payment.Status.EXPIRED)

        marked = mark_refunded([still_open.pk, expired.pk, self.refunded.pk])

        self.assertEqual(marked, [])
        self.assertEqual(
            dict(Payment.objects.filter(order=self.order).values_list("session_id", "refunded_at")),
            {"cs_open": None, "cs_expired": None, "cs_refunded": self.refunded_at},
        )
        self.assertEqual(self.statuses(), {"cs_open": "open", "cs_expired": "expired", "cs_refunded": "paid"})

    def test_mark_refunded_twice_changes_nothing_the_second_time(self):
        paid = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)
        mark_refunded([paid.pk])
        first = self.payment("cs_paid").refunded_at

        self.assertEqual(mark_refunded([paid.pk]), [])

        self.assertEqual(self.payment("cs_paid").refunded_at, first)

    def test_mark_refunded_returns_the_payments_it_marked_with_their_orders(self):
        paid = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)
        still_open = make_payment(self.order, "cs_open")

        marked = mark_refunded([paid.pk, still_open.pk, self.refunded.pk])

        self.assertEqual([payment.pk for payment in marked], [paid.pk])
        with self.assertNumQueries(0):
            self.assertEqual(marked[0].order.pk, self.order.pk)
        self.assertIsNotNone(marked[0].refunded_at)

    def test_mark_refunded_stores_the_time_it_is_given(self):
        paid = make_payment(self.order, "cs_paid", status=Payment.Status.PAID)
        when = timezone.now() - timedelta(hours=3)

        (marked,) = mark_refunded([paid.pk], now=when)

        self.assertEqual(marked.refunded_at, when)
        self.assertEqual(self.payment("cs_paid").refunded_at, when)
