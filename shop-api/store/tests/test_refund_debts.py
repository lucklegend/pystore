"""A payment flagged for its own money, for a second payment beside it, or for both, and staff refunding either."""
import re
from html import unescape

from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.test import TestCase
from django.utils import timezone

from store.cancel_by_staff import flag_money
from store.gateway import flag_second_payment, owes_own_refund
from store.models import Order, Payment
from store.payments import mark_paid
from store.paymongo import SessionState

from .factories import make_product, make_user
from .test_admin_payments import PaymentAdminTestCase
from .test_cancel_hitpay import make_request, make_sgd_order

LIST = "/admin/store/payment/"
BOTH = "Awaiting refund (this payment; check second payment too: B)"
SECOND_ONLY = "Awaiting refund (second payment: B)"


def paid_order() -> Order:
    return make_sgd_order(make_user("sgd-shopper"), make_product(price="10.00"), status=Order.Status.PAID)


def paid_request(order: Order, **overrides) -> Payment:
    return make_request(order, **({"status": Payment.Status.PAID, "provider_payment_id": "A"} | overrides))


def clear_flag(payment: Payment) -> None:
    Payment.objects.filter(pk=payment.pk).update(needs_refund=False)


class OwnRefundTests(TestCase):
    def setUp(self):
        self.order = paid_order()

    def assert_owes_own(self, payment: Payment, owes: bool) -> None:
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertEqual(owes_own_refund(payment), owes)

    def test_a_second_payment_alone_leaves_the_orders_own_payment_owing_nothing(self):
        payment = paid_request(self.order)

        flag_second_payment(payment, frozenset({"A", "B"}))
        self.assert_owes_own(payment, False)
        flag_second_payment(payment, frozenset({"A", "B", "C"}))
        self.assert_owes_own(payment, False)

    def test_cancelling_after_the_second_payment_was_dealt_with_makes_the_own_payment_due(self):
        payment = paid_request(self.order)
        flag_second_payment(payment, frozenset({"A", "B"}))
        clear_flag(payment)

        flag_money(self.order)

        self.assert_owes_own(payment, True)

    def test_cancelling_while_flagged_for_the_second_payment_makes_both_due(self):
        payment = paid_request(self.order)
        flag_second_payment(payment, frozenset({"A", "B"}))

        flag_money(self.order)

        self.assert_owes_own(payment, True)

    def test_a_second_payment_on_one_already_due_leaves_it_due(self):
        payment = paid_request(self.order, needs_refund=True)

        flag_second_payment(payment, frozenset({"A", "B"}))
        flag_second_payment(payment, frozenset({"A", "B", "C"}))

        self.assert_owes_own(payment, True)

    def test_a_debt_staff_cleared_does_not_come_back_with_a_second_payment(self):
        payment = paid_request(self.order)
        flag_money(self.order)
        clear_flag(payment)

        flag_second_payment(payment, frozenset({"A", "B"}))

        self.assert_owes_own(payment, False)

    def test_a_refunded_payment_owes_only_the_second_one(self):
        payment = paid_request(self.order, flagged_for="due", refunded_at=timezone.now())

        flag_second_payment(payment, frozenset({"A", "B"}))

        self.assert_owes_own(payment, False)

    def test_a_payment_confirmed_on_a_cancelled_order_owes_both(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)
        payment = make_request(self.order, needs_refund=True, flagged_for="A B")
        state = SessionState(
            "req_a", "", "paid", "card", "A", amount=payment.amount, currency="SGD", reference=str(self.order.pk)
        )

        self.assertFalse(mark_paid(payment, state))

        self.assert_owes_own(payment, True)


class StaffPagesTests(PaymentAdminTestCase):
    def setUp(self):
        super().setUp()
        self.order = paid_order()

    def order_form(self) -> dict[str, str]:
        """The order page's fields as a browser would post them unchanged."""
        html = self.client.get(self.order_url()).content.decode()
        form = {}
        for tag in re.findall(r"<input[^>]*>", html):
            attributes = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            is_unticked = attributes.get("type") == "checkbox" and not re.search(r"\schecked", tag)
            if "name" in attributes and attributes.get("type") != "submit" and not is_unticked:
                form[attributes["name"]] = unescape(attributes.get("value", "on"))
        return form | {"user": str(self.order.user_id), "status": self.order.status}

    def order_url(self) -> str:
        return f"/admin/store/order/{self.order.pk}/change/"

    def save_unticked(self, form: dict[str, str], **changes) -> None:
        self.assertIn("payments-0-needs_refund", form)
        posted = {name: value for name, value in form.items() if name != "payments-0-needs_refund"}
        response = self.client.post(self.order_url(), posted | changes)
        self.assertEqual(response.status_code, 302)

    def test_the_list_names_both_debts_or_only_the_second(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="B")
        self.assertContains(self.client.get(LIST), SECOND_ONLY)

        flag_money(self.order)

        self.assertContains(self.client.get(LIST), BOTH)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

    def test_unticking_in_the_save_that_cancels_keeps_the_flag(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="B")

        self.save_unticked(self.order_form(), status="cancelled")

        self.order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CANCELLED)
        self.assertTrue(payment.needs_refund)

    def test_unticking_on_a_page_opened_before_the_cancel_keeps_the_flag(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="B")
        stale = self.order_form()
        flag_money(self.order)

        self.save_unticked(stale)

        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

    def test_unticking_on_a_fresh_page_clears_the_flag(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="B")

        self.save_unticked(self.order_form())

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def confirmation(self, payment: Payment) -> str:
        data = {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [payment.pk], "index": 0}
        return self.client.post(LIST, data).content.decode()

    def confirm(self, html: str):
        fields = re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', html)
        return self.client.post(LIST, {name: unescape(value) for name, value in fields}, follow=True)

    def test_a_second_payment_that_lands_while_staff_confirm_is_not_marked_refunded(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="due")
        page = self.confirmation(payment)
        flag_second_payment(payment, frozenset({"A", "B"}))

        response = self.confirm(page)

        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertIsNone(payment.refunded_at)
        self.assertContains(response, "HitPay reported more money on it")
        self.assertNotContains(response, "skipped")

    def test_a_second_payment_named_on_the_page_is_marked_refunded_with_the_first(self):
        payment = paid_request(self.order, needs_refund=True, flagged_for="B due")
        page = self.confirmation(payment)

        self.assertIn("More than one payment", page)
        self.assertIn(f"Order #{self.order.pk}: A, B", page)
        self.confirm(page)

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)
        self.assertIsNotNone(payment.refunded_at)

    def test_an_order_cancelled_while_staff_confirm_does_not_stop_the_refund(self):
        payment = paid_request(self.order)
        page = self.confirmation(payment)
        self.assertNotIn("More than one payment", page)
        flag_money(self.order)

        self.confirm(page)

        payment.refresh_from_db()
        self.assertIsNotNone(payment.refunded_at)
