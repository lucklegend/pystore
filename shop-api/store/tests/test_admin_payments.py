"""The order admin's payment features: the needs-refund and payment-mode filters, the mode column, the Payment inline."""
from django.contrib import admin
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from store.admin import OrderAdmin, PaymentInline
from store.models import Order, Payment

from .factories import make_order, make_payment, make_product, make_user

CHANGELIST = "/admin/store/order/"


class PaymentAdminTestCase(TestCase):
    def setUp(self):
        self.admin = make_user(is_staff=True)
        self.admin.is_superuser = True
        self.admin.save()
        self.client.force_login(self.admin)
        self.shopper = make_user("shopper")
        self.product = make_product(price="10.00")

    def order(self, status=Order.Status.PENDING) -> Order:
        return make_order(self.shopper, [(self.product, 3)], status=status)

    def listed(self, **query) -> set[int]:
        response = self.client.get(CHANGELIST, query)
        self.assertEqual(response.status_code, 200)
        return {order.pk for order in response.context["cl"].result_list}


class NeedsRefundFilterTests(PaymentAdminTestCase):
    def test_yes_lists_only_orders_holding_a_payment_flagged_for_refund(self):
        flagged = self.order(Order.Status.CANCELLED)
        make_payment(flagged, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        clean = self.order(Order.Status.PAID)
        make_payment(clean, "cs_2", status=Payment.Status.PAID)
        self.order()  # no payment at all

        self.assertEqual(self.listed(needs_refund="yes"), {flagged.pk})

    def test_an_order_with_two_flagged_payments_is_listed_once(self):
        order = self.order(Order.Status.PAID)
        make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        make_payment(order, "cs_2", status=Payment.Status.PAID, needs_refund=True)

        response = self.client.get(CHANGELIST, {"needs_refund": "yes"})

        self.assertEqual(len(response.context["cl"].result_list), 1)

    def test_without_the_filter_every_order_is_listed(self):
        a = self.order()
        b = self.order(Order.Status.CANCELLED)
        make_payment(b, "cs_1", status=Payment.Status.PAID, needs_refund=True)

        self.assertEqual(self.listed(), {a.pk, b.pk})

    def test_the_filter_is_offered_in_the_sidebar(self):
        response = self.client.get(CHANGELIST)

        self.assertContains(response, "needs refund")


class PaymentModeTests(PaymentAdminTestCase):
    def setUp(self):
        super().setUp()
        self.test_order = self.order(Order.Status.PAID)
        make_payment(self.test_order, "cs_t", status=Payment.Status.PAID, mode=Payment.Mode.TEST)
        self.live_order = self.order(Order.Status.PAID)
        make_payment(self.live_order, "cs_l", status=Payment.Status.PAID, mode=Payment.Mode.LIVE)
        self.unpaid_order = self.order()

    def test_the_filter_narrows_to_the_chosen_mode(self):
        self.assertEqual(self.listed(payment_mode="test"), {self.test_order.pk})
        self.assertEqual(self.listed(payment_mode="live"), {self.live_order.pk})

    def test_an_unknown_mode_filters_nothing(self):
        self.assertEqual(
            self.listed(payment_mode="bogus"), {self.test_order.pk, self.live_order.pk, self.unpaid_order.pk}
        )

    def test_an_order_with_sessions_in_both_modes_matches_each_and_is_listed_once(self):
        make_payment(self.test_order, "cs_t2", mode=Payment.Mode.LIVE)

        self.assertIn(self.test_order.pk, self.listed(payment_mode="live"))
        response = self.client.get(CHANGELIST, {"payment_mode": "live"})
        self.assertEqual(len(response.context["cl"].result_list), 2)

    def test_the_column_names_the_mode_and_is_empty_for_an_order_with_no_payment(self):
        model_admin = admin.site._registry[Order]
        orders = {o.pk: o for o in model_admin.get_queryset(RequestFactory().get(CHANGELIST))}

        self.assertEqual(model_admin.payment_mode(orders[self.test_order.pk]), "Test")
        self.assertEqual(model_admin.payment_mode(orders[self.live_order.pk]), "Live")
        self.assertEqual(model_admin.payment_mode(orders[self.unpaid_order.pk]), "")

    def test_the_column_is_on_the_changelist(self):
        self.assertIn("payment_mode", OrderAdmin.list_display)

        self.assertContains(self.client.get(CHANGELIST), "Payment mode")

    def test_the_changelist_query_count_does_not_grow_with_the_number_of_orders(self):
        def queries() -> int:
            with CaptureQueriesContext(connection) as captured:
                self.client.get(CHANGELIST)
            return len(captured)

        before = queries()
        for number in range(5):
            make_payment(self.order(), f"cs_more{number}")

        self.assertEqual(queries(), before)


class PaymentInlineTests(PaymentAdminTestCase):
    def test_the_inline_shows_the_orders_sessions_without_adding_or_deleting(self):
        order = self.order(Order.Status.PAID)
        make_payment(order, "cs_visible", status=Payment.Status.PAID)
        inline = PaymentInline(Order, admin.site)
        request = RequestFactory().get("/")
        request.user = self.admin

        response = self.client.get(f"{CHANGELIST}{order.pk}/change/")

        self.assertContains(response, "cs_visible")
        self.assertFalse(inline.has_add_permission(request))
        self.assertFalse(inline.can_delete)
        self.assertEqual(
            [name for name in inline.fields if name not in inline.readonly_fields], ["needs_refund"]
        )

    def form_data(self, order: Order, payment: Payment, **overrides) -> dict[str, str]:
        data = {
            "user": str(order.user_id),
            "status": order.status,
            "items-TOTAL_FORMS": "0",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "payments-TOTAL_FORMS": "1",
            "payments-INITIAL_FORMS": "1",
            "payments-MIN_NUM_FORMS": "0",
            "payments-MAX_NUM_FORMS": "1000",
            "payments-0-id": str(payment.pk),
            "payments-0-order": str(order.pk),
        }
        return data | overrides

    def save(self, order: Order, payment: Payment, **overrides):
        return self.client.post(f"{CHANGELIST}{order.pk}/change/", self.form_data(order, payment, **overrides))

    def test_staff_can_clear_needs_refund(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)

        response = self.save(order, payment)  # an unticked box is absent from the post

        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_leaving_the_box_ticked_keeps_it(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)

        self.save(order, payment, **{"payments-0-needs_refund": "on"})

        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

    def test_staff_cannot_set_needs_refund_on_a_payment_that_does_not_have_it(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)

        self.save(order, payment, **{"payments-0-needs_refund": "on"})

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_the_other_payment_fields_cannot_be_changed_from_the_admin(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.OPEN, needs_refund=True)

        self.save(
            order,
            payment,
            **{"payments-0-status": "paid", "payments-0-amount": "1.00", "payments-0-session_id": "cs_hacked"},
        )

        payment.refresh_from_db()
        self.assertEqual(
            (payment.status, str(payment.amount), payment.session_id), ("open", "30.00", "cs_1")
        )

    def test_a_payment_cannot_be_added_from_the_admin(self):
        order = self.order()

        self.client.post(
            f"{CHANGELIST}{order.pk}/change/",
            {
                "user": str(order.user_id),
                "status": order.status,
                "items-TOTAL_FORMS": "0",
                "items-INITIAL_FORMS": "0",
                "payments-TOTAL_FORMS": "1",
                "payments-INITIAL_FORMS": "0",
                "payments-0-session_id": "cs_new",
            },
        )

        self.assertFalse(Payment.objects.exists())
