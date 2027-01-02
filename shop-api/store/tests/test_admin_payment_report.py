"""The Payments list in /admin/: its columns, filters, search, totals and drill-down, who sees it, and that it is
read-only apart from the "Mark selected payments as refunded" action."""
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from decimal import Decimal
from unittest.mock import patch

from django.contrib import admin
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.utils import label_for_field
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.text import capfirst

from store.models import Order, Payment
from store.payments import mark_refunded

from .factories import make_order, make_payment, make_user
from .test_admin_payments import CHANGELIST as ORDERS
from .test_admin_payments import PaymentAdminTestCase

LIST = "/admin/store/payment/"


def totals(response) -> list[tuple[str, str, int, Decimal, int, Decimal, int, Decimal]]:
    """The totals the page was given, as (mode, currency, then each count and sum) per row."""
    return [
        (
            row.mode,
            row.currency,
            row.received_count,
            row.received,
            row.refunded_count,
            row.refunded,
            row.awaiting_refund_count,
            row.awaiting_refund,
        )
        for row in response.context["payment_totals"]
    ]


class PaymentListTestCase(PaymentAdminTestCase):
    """Session ids hold no digits, so a search for an order number can only match the order."""

    def paid(self, session_id: str, order: Order | None = None, **overrides) -> Payment:
        fields = {
            "status": Payment.Status.PAID,
            "paid_at": timezone.now(),
            "provider_payment_id": f"pay_{session_id.removeprefix('cs_')}",
        }
        return make_payment(order or self.order(Order.Status.PAID), session_id, **(fields | overrides))

    def page(self, query: str = "", client: Client | None = None):
        response = (client or self.client).get(LIST + query)
        self.assertEqual(response.status_code, 200)
        return response

    def shown(self, query: str = "") -> set[int]:
        return {payment.pk for payment in self.page(query).context["cl"].result_list}

    def choice(self, title: str, display: str) -> str:
        """The query string of a sidebar filter's choice, as its link carries it."""
        cl = self.page().context["cl"]
        for spec in cl.filter_specs:
            if str(spec.title) == title:
                for choice in spec.choices(cl):
                    if str(choice["display"]) == display:
                        return choice["query_string"]
        raise AssertionError(f"no {display!r} under By {title}")


class ColumnTests(PaymentListTestCase):
    def test_the_columns_are_in_the_designed_order(self):
        model_admin = admin.site.get_model_admin(Payment)

        self.assertEqual(
            # The admin's list template capitalises each heading, as here.
            [capfirst(label_for_field(name, Payment, model_admin)) for name in model_admin.list_display],
            [
                "Started",
                "Order",
                "Shopper",
                "Amount",
                "Mode",
                "Method",
                "Status",
                "Paid at",
                "Provider reference",
                "Refund",
            ],
        )
        self.assertEqual(model_admin.list_display_links, ["started"])

    def test_each_row_links_its_order_and_shows_the_shopper_amount_and_reference(self):
        payment = self.paid("cs_alpha", amount=Decimal("1234.50"), method=Payment.Method.GCASH)

        response = self.page()

        self.assertContains(
            response, f'<a href="{ORDERS}{payment.order_id}/change/">Order #{payment.order_id}</a>', html=True
        )
        self.assertContains(response, "shopper")
        self.assertContains(response, "1,234.50 PHP")
        self.assertContains(response, "GCash")
        self.assertContains(response, "pay_alpha")
        self.assertContains(response, f'href="{LIST}{payment.pk}/change/')

    def test_the_refund_column_says_awaiting_refunded_with_its_manila_time_or_nothing(self):
        model_admin = admin.site.get_model_admin(Payment)
        awaiting = self.paid("cs_awaiting", needs_refund=True)
        refunded = self.paid("cs_refunded", needs_refund=True, refunded_at=datetime(2026, 12, 16, 2, 2, tzinfo=UTC))
        settled = self.paid("cs_settled")

        self.assertEqual(model_admin.refund(awaiting), "Awaiting refund")
        self.assertEqual(model_admin.refund(refunded), "Refunded Dec. 16, 2026, 10:02 a.m.")
        self.assertEqual(model_admin.refund(settled), "")
        self.assertContains(self.page(), "Refunded Dec. 16, 2026, 10:02 a.m.")

    def test_a_shoppers_name_is_escaped(self):
        self.paid("cs_alpha", order=make_order(make_user("<b>eve</b>"), [(self.product, 1)]))

        response = self.page()

        self.assertContains(response, "&lt;b&gt;eve&lt;/b&gt;")
        self.assertNotContains(response, "<b>eve</b>")

    def test_no_checkout_url_is_shown_on_the_list_or_the_payment_page(self):
        payment = make_payment(self.order(), "cs_open")

        self.assertNotContains(self.page(), "checkout.example")
        self.assertNotContains(self.client.get(f"{LIST}{payment.pk}/change/"), "checkout.example")

    def test_the_page_keeps_the_per_page_choice(self):
        self.assertContains(self.page(), "per_page=20")

    def test_the_query_count_does_not_grow_with_the_number_of_payments(self):
        def queries() -> int:
            with CaptureQueriesContext(connection) as captured:
                self.page()
            return len(captured)

        self.paid("cs_one")
        self.paid("cs_two")
        before = queries()
        for name in ("cs_three", "cs_four", "cs_five", "cs_six"):
            self.paid(name, order=make_order(make_user(), [(self.product, 1)]))

        self.assertEqual(queries(), before)


class FilterTests(PaymentListTestCase):
    def setUp(self):
        super().setUp()
        self.open = make_payment(self.order(), "cs_open")
        self.expired = make_payment(self.order(Order.Status.CANCELLED), "cs_expired", status=Payment.Status.EXPIRED)
        self.live = self.paid("cs_live", mode=Payment.Mode.LIVE, method=Payment.Method.GCASH)
        self.awaiting = self.paid(
            "cs_awaiting",
            order=self.order(Order.Status.CANCELLED),
            method=Payment.Method.CARD,
            needs_refund=True,
            paid_at=timezone.now() - timedelta(days=3),
        )
        self.refunded = self.paid("cs_refunded", order=self.order(Order.Status.CANCELLED), refunded_at=timezone.now())
        self.pending = self.paid("cs_pending", order=self.order())
        self.pending_refunded = self.paid("cs_pending_refunded", order=self.order(), refunded_at=timezone.now())

    def test_by_status(self):
        self.assertEqual(self.shown(self.choice("status", "Open")), {self.open.pk})
        self.assertEqual(self.shown(self.choice("status", "Expired")), {self.expired.pk})

    def test_by_method(self):
        self.assertEqual(self.shown(self.choice("method", "GCash")), {self.live.pk})
        self.assertEqual(self.shown(self.choice("method", "Card")), {self.awaiting.pk})

    def test_by_mode(self):
        self.assertEqual(self.shown(self.choice("mode", "Live")), {self.live.pk})

    def test_by_paid_at(self):
        today = self.shown(self.choice("paid at", "Today"))

        self.assertEqual(today, {self.live.pk, self.refunded.pk, self.pending.pk, self.pending_refunded.pk})
        self.assertIn(self.awaiting.pk, self.shown(self.choice("paid at", "Past 7 days")))
        self.assertEqual(self.shown(self.choice("paid at", "No date")), {self.open.pk, self.expired.pk})

    def test_by_refund(self):
        self.assertEqual(self.shown(self.choice("refund", "Awaiting refund")), {self.awaiting.pk})
        self.assertEqual(
            self.shown(self.choice("refund", "Refunded")), {self.refunded.pk, self.pending_refunded.pk}
        )

    def test_by_order_pending_already_paid_leaves_out_refunded_payments_and_paid_orders(self):
        self.assertEqual(self.shown(self.choice("order", "Pending, already paid")), {self.pending.pk})

    def test_the_totals_follow_the_filters(self):
        response = self.page(self.choice("mode", "Live"))

        self.assertEqual(
            totals(response), [("live", "PHP", 1, Decimal("30.00"), 0, Decimal("0.00"), 0, Decimal("0.00"))]
        )


class SearchTests(PaymentListTestCase):
    def setUp(self):
        super().setUp()
        self.wanted = self.paid("cs_alpha")
        self.other = self.paid("cs_beta")

    def search(self, term: str) -> set[int]:
        return {payment.pk for payment in self.page(f"?q={term}").context["cl"].result_list}

    def test_an_order_number_with_or_without_a_hash_finds_its_payments(self):
        self.assertEqual(self.search(str(self.wanted.order_id)), {self.wanted.pk})
        self.assertEqual(self.search(f"%23{self.wanted.order_id}"), {self.wanted.pk})

    def test_an_order_number_leaves_out_payments_whose_paymongo_ids_hold_its_digits(self):
        number = self.wanted.order_id
        self.paid(f"cs_x{number}y", provider_payment_id=f"pay_x{number}y")

        self.assertEqual(self.search(str(number)), {self.wanted.pk})
        self.assertEqual(self.search(f"%23{number}"), {self.wanted.pk})

    def test_a_number_no_order_has_finds_nothing(self):
        self.paid("cs_x987654y", provider_payment_id="pay_x987654y")

        self.assertEqual(self.search("987654"), set())

    def test_a_paymongo_reference_or_a_checkout_session_finds_its_payment(self):
        self.assertEqual(self.search("pay_alpha"), {self.wanted.pk})
        self.assertEqual(self.search("cs_beta"), {self.other.pk})

    def test_words_long_numbers_and_an_empty_term_never_error(self):
        self.assertEqual(self.search("abc"), set())
        self.assertEqual(self.search("1" * 30), set())
        self.assertEqual(self.search(""), {self.wanted.pk, self.other.pk})

    def test_the_totals_follow_the_search(self):
        response = self.page("?q=pay_alpha")

        self.assertEqual([row[2] for row in totals(response)], [1])

    def test_the_search_box_explains_what_it_searches(self):
        self.assertContains(
            self.page(),
            "Search by order number (12 or #12), provider reference (PayMongo&#x27;s start with pay_) or checkout "
            "session (PayMongo&#x27;s start with cs_).",
        )


class TotalsTests(PaymentListTestCase):
    def test_counts_paid_payments_only_with_test_and_live_apart(self):
        make_payment(self.order(), "cs_open")
        make_payment(self.order(Order.Status.CANCELLED), "cs_expired", status=Payment.Status.EXPIRED)
        self.paid("cs_live", mode=Payment.Mode.LIVE)
        self.paid("cs_awaiting", order=self.order(Order.Status.CANCELLED), needs_refund=True)
        self.paid("cs_refunded", order=self.order(Order.Status.CANCELLED), refunded_at=timezone.now())

        response = self.page()

        self.assertEqual(
            totals(response),
            [
                ("live", "PHP", 1, Decimal("30.00"), 0, Decimal("0.00"), 0, Decimal("0.00")),
                ("test", "PHP", 2, Decimal("60.00"), 1, Decimal("30.00"), 1, Decimal("30.00")),
            ],
        )
        self.assertContains(response, "Totals for this list")
        self.assertContains(response, "No real money")

    def test_with_no_paid_payment_the_totals_say_so(self):
        make_payment(self.order(), "cs_open")

        response = self.page()

        self.assertEqual(totals(response), [])
        self.assertContains(response, "No paid payments in this list.")


class DrillDownTests(PaymentListTestCase):
    def test_a_day_holds_the_payments_paid_on_that_manila_day_and_the_totals_follow(self):
        evening = self.paid("cs_evening", paid_at=datetime(2026, 12, 14, 15, 30, tzinfo=UTC))  # 23:30 in Manila
        night = self.paid("cs_night", paid_at=datetime(2026, 12, 14, 16, 30, tzinfo=UTC))  # 00:30 on the 15th
        self.paid("cs_november", paid_at=datetime(2026, 11, 14, 4, 0, tzinfo=UTC))

        fourteenth = self.page("?paid_at__year=2026&paid_at__month=12&paid_at__day=14")
        fifteenth = self.shown("?paid_at__year=2026&paid_at__month=12&paid_at__day=15")
        december = self.page("?paid_at__year=2026&paid_at__month=12")

        self.assertEqual({payment.pk for payment in fourteenth.context["cl"].result_list}, {evening.pk})
        self.assertEqual([row[2] for row in totals(fourteenth)], [1])
        self.assertEqual(fifteenth, {night.pk})
        self.assertEqual([row[2] for row in totals(december)], [2])

    def test_the_manila_midnight_itself_starts_the_next_day(self):
        last_second = self.paid("cs_last", paid_at=datetime(2026, 12, 14, 15, 59, 59, tzinfo=UTC))
        midnight = self.paid("cs_midnight", paid_at=datetime(2026, 12, 14, 16, 0, 0, tzinfo=UTC))

        self.assertEqual(self.shown("?paid_at__year=2026&paid_at__month=12&paid_at__day=14"), {last_second.pk})
        self.assertEqual(self.shown("?paid_at__year=2026&paid_at__month=12&paid_at__day=15"), {midnight.pk})

    def test_a_payment_in_the_first_hours_of_a_manila_month_is_in_that_month_not_the_utc_one(self):
        new_year = self.paid("cs_new_year", paid_at=datetime(2026, 12, 31, 16, 30, tzinfo=UTC))  # 00:30 on 1 Jan

        self.assertEqual(self.shown("?paid_at__year=2027&paid_at__month=1"), {new_year.pk})
        self.assertEqual(self.shown("?paid_at__year=2026&paid_at__month=12"), set())

    def test_today_is_the_manila_day_not_the_utc_one(self):
        before_midnight = self.paid("cs_before", paid_at=datetime(2026, 12, 14, 15, 30, tzinfo=UTC))
        after_midnight = self.paid("cs_after", paid_at=datetime(2026, 12, 14, 16, 10, tzinfo=UTC))
        # 00:30 on the 15th in Manila, still the 14th in UTC.
        with patch.object(timezone, "now", return_value=datetime(2026, 12, 14, 16, 30, tzinfo=UTC)):
            today = self.shown(self.choice("paid at", "Today"))

        self.assertEqual(today, {after_midnight.pk})
        self.assertNotIn(before_midnight.pk, today)


class EmptyListTests(PaymentListTestCase):
    def test_with_no_payment_at_all_the_page_opens_with_no_rows_and_no_totals(self):
        response = self.page()

        self.assertEqual(list(response.context["cl"].result_list), [])
        self.assertEqual(totals(response), [])
        self.assertContains(response, "No paid payments in this list.")


class AccessTests(PaymentListTestCase):
    """Every staff user sees the list and may mark refunds, with no permission granted. Nobody edits a payment."""

    def setUp(self):
        super().setUp()
        self.staff = make_user(is_staff=True)
        # Out of Moderators too, so the account holds no permission at all.
        self.staff.groups.clear()
        self.assertEqual(self.staff.get_all_permissions(), set())
        self.staff_client = Client()
        self.staff_client.force_login(self.staff)

    def test_staff_with_no_permission_see_the_list_its_totals_and_the_action(self):
        payment = self.paid("cs_alpha")

        response = self.page(client=self.staff_client)

        self.assertEqual({row.pk for row in response.context["cl"].result_list}, {payment.pk})
        self.assertEqual([row[2] for row in totals(response)], [1])
        self.assertContains(response, "Select payment to view")
        self.assertEqual(
            [value for value, _ in response.context["action_form"].fields["action"].choices],
            ["", "mark_refunded_action"],
        )
        self.assertContains(response, f'name="{ACTION_CHECKBOX_NAME}" value="{payment.pk}"')

    def test_staff_with_no_permission_find_payments_on_the_admin_index_as_a_view_link(self):
        response = self.staff_client.get("/admin/")

        store = next(app for app in response.context["app_list"] if app["app_label"] == "store")
        self.assertEqual([model["object_name"] for model in store["models"]], ["Payment"])
        self.assertTrue(store["models"][0]["view_only"])
        self.assertEqual(store["models"][0]["admin_url"], LIST)

    def test_a_user_who_isnt_staff_is_sent_to_the_admin_login(self):
        payment = self.paid("cs_alpha")
        self.client.force_login(make_user())

        for url in (LIST, f"{LIST}{payment.pk}/change/"):
            with self.subTest(url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 302)
                self.assertTrue(response["Location"].startswith("/admin/login/"))

    def test_the_address_bar_filters_only_by_what_the_list_offers(self):
        """Any other lookup would let staff guess an open session's hidden checkout_url a character at a time, or
        run a regular expression of their own on the server."""
        payment = make_payment(self.order(), "cs_open")

        for lookup in (
            "checkout_url__startswith=https",
            "checkout_url__regex=^https",
            f"id={payment.pk}&checkout_url__contains=checkout",
            "session_id__regex=^cs",
            "status__regex=^o",
            "order__user__password__startswith=a",
        ):
            for client in (self.client, self.staff_client):
                with self.subTest(lookup, superuser=client is self.client):
                    self.assertEqual(client.get(f"{LIST}?{lookup}").status_code, 400)

    def test_every_filter_and_drill_down_link_on_the_list_opens(self):
        self.paid("cs_alpha")
        self.paid("cs_beta", paid_at=timezone.now() - timedelta(days=400))
        page = self.page()
        cl = page.context["cl"]
        links = [choice["query_string"] for spec in cl.filter_specs for choice in spec.choices(cl)]
        self.assertGreater(len(links), len(cl.filter_specs))

        for link in (*links, "?paid_at__year=2026", "?paid_at__year=2026&paid_at__month=12&paid_at__day=1", "?e=1"):
            with self.subTest(link):
                self.assertEqual(self.staff_client.get(LIST + link).status_code, 200)

    def test_nobody_can_add_or_delete_a_payment(self):
        payment = self.paid("cs_alpha")

        for client in (self.client, self.staff_client):
            with self.subTest(superuser=client is self.client):
                self.assertEqual(client.get(f"{LIST}add/").status_code, 403)
                self.assertEqual(client.post(f"{LIST}{payment.pk}/delete/", {"post": "yes"}).status_code, 403)
                actions = client.get(LIST).context["action_form"].fields["action"].choices
                self.assertNotIn("delete_selected", [value for value, _ in actions])
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())

    def test_the_payment_page_is_read_only_for_everyone(self):
        payment = self.paid("cs_alpha")
        url = f"{LIST}{payment.pk}/change/"

        for client in (self.client, self.staff_client):
            with self.subTest(superuser=client is self.client):
                page = client.get(url)
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, "View payment")
                self.assertContains(page, "Provider reference")
                self.assertContains(page, "Checkout session")
                self.assertNotContains(page, 'name="_save"')
                self.assertNotContains(page, "checkout.example")
                saved = client.post(url, {"amount": "1.00", "status": "open", "refunded_at_0": "2026-12-01"})
                self.assertEqual(saved.status_code, 403)
        payment.refresh_from_db()
        self.assertEqual((payment.amount, payment.status, payment.refunded_at), (Decimal("30.00"), "paid", None))

    def test_staff_with_no_permission_mark_a_payment_refunded_through_the_list(self):
        payment = self.paid("cs_alpha", order=self.order(Order.Status.CANCELLED), needs_refund=True)
        self.assertEqual(self.listed(needs_refund="yes"), {payment.order_id})

        page = self.staff_client.post(
            LIST, {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [payment.pk], "index": 0}
        )
        self.assertTemplateUsed(page, "admin/store/payment/mark_refunded_confirmation.html")
        self.assertContains(page, f'name="{ACTION_CHECKBOX_NAME}" value="{payment.pk}"')
        payment.refresh_from_db()
        self.assertIsNone(payment.refunded_at)
        confirmed = self.staff_client.post(
            LIST, {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [payment.pk], "post": "yes"}
        )

        self.assertRedirects(confirmed, LIST, fetch_redirect_response=False)
        payment.refresh_from_db()
        self.assertIsNotNone(payment.refunded_at)
        self.assertFalse(payment.needs_refund)

    def confirm_from_the_last_page(self, *, refunded_meanwhile: int):
        """Open the confirmation for the only payment on page 3 of those awaiting a refund, let another staff member
        mark some others refunded, then post the page's own form to the address it names."""
        payments = [
            self.paid(f"cs_{letter}", order=self.order(Order.Status.CANCELLED), needs_refund=True)
            for letter in "abcdefghijklmnopqrstu"
        ]
        url = f"{LIST}?refund=awaiting&per_page=10&p=3"
        [last] = self.page(url.removeprefix(LIST), self.staff_client).context["cl"].result_list
        selected = {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [last.pk]}
        page = self.staff_client.post(url, selected | {"index": 0})
        action = unescape(re.search(r'<form method="post" action="([^"]*)"', page.content.decode())[1])
        mark_refunded([payment.pk for payment in payments if payment != last][:refunded_meanwhile])

        response = self.staff_client.post(action, selected | {"post": "yes"}, follow=True)

        last.refresh_from_db()
        return last, response

    def test_a_refund_confirmed_from_a_page_that_no_longer_exists_is_still_recorded(self):
        payment, response = self.confirm_from_the_last_page(refunded_meanwhile=1)

        self.assertIsNotNone(payment.refunded_at)
        self.assertEqual([str(message) for message in response.context["messages"]], ["1 payment marked as refunded."])

    def test_marking_the_last_payment_on_a_page_goes_back_to_the_list_with_its_filters(self):
        payment, response = self.confirm_from_the_last_page(refunded_meanwhile=0)

        self.assertIsNotNone(payment.refunded_at)
        self.assertEqual(response.redirect_chain, [(f"{LIST}?refund=awaiting&per_page=10", 302)])
        self.assertEqual(response.context["cl"].result_count, 20)

    def test_a_payment_whose_order_left_the_filter_before_staff_confirmed_is_still_marked(self):
        payment = self.paid("cs_alpha", order=self.order())
        url = f"{LIST}?order_state=paid_pending"
        selected = {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [payment.pk]}
        page = self.staff_client.post(url, selected | {"index": 0})
        self.assertTemplateUsed(page, "admin/store/payment/mark_refunded_confirmation.html")
        # Another staff member sets the order to Paid while the confirmation page is open.
        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.PAID)

        self.staff_client.post(url, selected | {"post": "yes"})

        payment.refresh_from_db()
        self.assertIsNotNone(payment.refunded_at)
        self.assertEqual(self.listed(needs_refund="yes"), set())
