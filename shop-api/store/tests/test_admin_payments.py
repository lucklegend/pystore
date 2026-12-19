"""The order admin's payment features: the needs-refund and payment-mode filters, the mode column, the Payment inline."""
from html.parser import HTMLParser

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from store.admin import OrderAdmin, PaymentInline
from store.models import Order, Payment
from store.paymongo import SessionState
from store.payments import mark_paid

from .factories import make_order, make_payment, make_product, make_user

CHANGELIST = "/admin/store/order/"


class FormFields(HTMLParser):
    """What a browser would post from one form on a page: its enabled fields, ticked boxes and selected options.

    Submit buttons are left out, as a browser sends only the one pressed.
    """

    def __init__(self, form_id: str) -> None:
        super().__init__()
        self.form_id = form_id
        self.inside = False
        self.select: str | None = None
        self.fields: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self.inside = attributes.get("id") == self.form_id
            return
        name = attributes.get("name")
        if not self.inside or "disabled" in attributes:
            return
        if tag == "input" and name:
            kind = attributes.get("type", "text")
            if kind in ("submit", "button", "image", "reset", "file"):
                return
            if kind in ("checkbox", "radio") and "checked" not in attributes:
                return
            self.add(name, attributes.get("value") or ("on" if kind in ("checkbox", "radio") else ""))
        elif tag == "select":
            self.select = name
        elif tag == "option" and self.select and "selected" in attributes:
            self.add(self.select, attributes.get("value") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None

    def add(self, name: str, value: str) -> None:
        self.fields.setdefault(name, []).append(value)


def posted_form(response: HttpResponse, form_id: str) -> dict[str, list[str]]:
    """The data a browser would post from the page's form with this id, as the page was rendered."""
    parser = FormFields(form_id)
    parser.feed(response.content.decode())
    return parser.fields


def pay(payment: Payment) -> None:
    """Record the payment as paid, as the webhook or the return check would."""
    mark_paid(
        payment,
        SessionState(
            id=payment.session_id,
            checkout_url=payment.checkout_url,
            status="paid",
            method="gcash",
            payment_id=f"pay_{payment.session_id}",
        ),
    )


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

    def test_the_inline_shows_the_paymongo_reference_and_when_the_payment_was_refunded(self):
        order = self.order(Order.Status.CANCELLED)
        make_payment(
            order, "cs_1", status=Payment.Status.PAID, provider_payment_id="pay_shown", refunded_at=timezone.now()
        )

        response = self.client.get(f"{CHANGELIST}{order.pk}/change/")

        self.assertContains(response, "PayMongo reference")
        self.assertContains(response, "pay_shown")
        self.assertContains(response, "Refunded at")
        self.assertNotContains(response, "checkout.example")

    def test_staff_with_no_payment_permission_see_the_inline_and_can_clear_needs_refund(self):
        staff = make_user(is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(codename__in=["view_order", "change_order"]))
        self.client.force_login(staff)
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        url = f"{CHANGELIST}{order.pk}/change/"
        data = posted_form(self.client.get(url), "order_form")
        self.assertEqual(data["payments-0-needs_refund"], ["on"])
        del data["payments-0-needs_refund"]

        self.client.post(url, data | {"_save": ["Save"]})

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def form_data(self, order: Order, payment: Payment, **overrides) -> dict[str, str]:
        """The change page's post as a browser sends it for these rows, the box unticked unless overridden.

        The page renders a hidden copy of each field's value beside it. needs_refund's copy is drawn disabled
        with its box when the flag is clear, so it is posted only when the flag was set.
        """
        rendered = {"initial-payments-0-needs_refund": "True"} if payment.needs_refund else {}
        data = {
            "user": str(order.user_id),
            "status": order.status,
            "initial-status": order.status,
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
        return data | rendered | overrides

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

    def test_refunded_at_cannot_be_posted_from_the_order_page(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)

        self.save(order, payment, **{"payments-0-refunded_at_0": "2026-12-01", "payments-0-refunded_at_1": "10:00"})

        payment.refresh_from_db()
        self.assertIsNone(payment.refunded_at)

    def test_a_forged_rendered_value_still_cannot_set_it(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)

        self.save(order, payment, **{"initial-payments-0-needs_refund": "True", "payments-0-needs_refund": "on"})

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_a_late_payment_is_not_cleared_by_a_page_opened_before_it(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1")
        url = f"{CHANGELIST}{order.pk}/change/"
        data = posted_form(self.client.get(url), "order_form")
        pay(payment)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

        response = self.client.post(url, data | {"_save": ["Save"]})

        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

    def test_unticking_the_box_on_the_page_clears_it(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        url = f"{CHANGELIST}{order.pk}/change/"
        data = posted_form(self.client.get(url), "order_form")
        self.assertEqual(data["payments-0-needs_refund"], ["on"])
        del data["payments-0-needs_refund"]

        self.client.post(url, data | {"_save": ["Save"]})

        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_a_flag_another_staff_member_cleared_meanwhile_stays_cleared(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        data = self.form_data(order, payment)
        Payment.objects.filter(pk=payment.pk).update(needs_refund=False)

        response = self.client.post(f"{CHANGELIST}{order.pk}/change/", data)

        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)

    def test_a_page_that_does_not_post_the_rendered_value_never_clears_it(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        data = self.form_data(order, payment)
        del data["initial-payments-0-needs_refund"]

        self.client.post(f"{CHANGELIST}{order.pk}/change/", data)

        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)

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
