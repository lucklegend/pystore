"""The Payments list's "Mark selected payments as refunded" action and its confirmation page.

The action runs on a plain ModelAdmin, registered on an admin site of this module's own with the URLs the page
links to, so these tests don't need PaymentAdmin.
"""
import re
from html import unescape
from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib import admin
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import SUCCESS, WARNING, get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone
from django.utils.html import strip_tags

from store.models import Order, Payment
from store.payments import mark_refunded
from store.refund_action import mark_refunded_action

from .factories import make_order, make_payment, make_product, make_user

site = admin.AdminSite(name="admin")
site.register(Order)
site.register(Payment, actions=[mark_refunded_action])
urlpatterns = [path("admin/", site.urls)]

CHANGELIST = "/admin/store/payment/"
NONE_MARKABLE = (
    "None of the selected payments can be marked as refunded. Only paid payments that aren't already refunded can be."
)
ONE_SKIPPED = "1 payment skipped: not paid, or already refunded."
STILL_PAID = "Order #{} is still Paid, but its payment has been refunded. Cancel it if it shouldn't ship."


def text(html: str) -> str:
    """What a reader sees: tags removed, entities decoded and whitespace collapsed."""
    return " ".join(unescape(strip_tags(html)).split())


def listed(response: TemplateResponse) -> list[str]:
    """The text of each list item in the page's content, in order."""
    content = response.rendered_content.split('id="content"', 1)[1]
    return [text(item) for item in re.findall(r"<li>(.*?)</li>", content, re.DOTALL)]


def posted_pks(html: str) -> list[str]:
    return re.findall(rf'<input type="hidden" name="{ACTION_CHECKBOX_NAME}" value="([^"]*)">', html)


@override_settings(ROOT_URLCONF=__name__)
class RefundActionTestCase(TestCase):
    def setUp(self):
        # Staff, with no payment permission granted: the rule lets every staff user mark refunds.
        self.staff = make_user(is_staff=True)
        self.shopper = make_user("shopper")
        self.product = make_product(price="10.00")
        self.modeladmin = site.get_model_admin(Payment)

    def order(self, status=Order.Status.PAID) -> Order:
        return make_order(self.shopper, [(self.product, 3)], status=status)

    def paid(self, order: Order, session_id: str, **overrides) -> Payment:
        fields = {"provider_payment_id": f"pay_{session_id}", "paid_at": timezone.now()}
        return make_payment(order, session_id, status=Payment.Status.PAID, **(fields | overrides))

    def act(
        self,
        payments: list[Payment],
        *,
        confirm: bool = False,
        user=None,
        queryset: QuerySet[Payment] | QuerySet[Order] | None = None,
    ) -> tuple[HttpRequest, TemplateResponse | None]:
        """Run the action as Django does for a POST selecting these payments: from the list or, with confirm, from
        the confirmation page. The queryset defaults to the selected payments, as Django passes without select_across.
        """
        data = {ACTION_CHECKBOX_NAME: [str(payment.pk) for payment in payments], "action": "mark_refunded_action"}
        if confirm:
            data["post"] = "yes"
        request = RequestFactory().post(CHANGELIST, data)
        request.user = user or self.staff
        SessionMiddleware(lambda request: None).process_request(request)
        MessageMiddleware(lambda request: None).process_request(request)
        if queryset is None:
            queryset = Payment.objects.filter(pk__in=[payment.pk for payment in payments])
        return request, mark_refunded_action(self.modeladmin, request, queryset)

    def notices(self, request: HttpRequest) -> list[tuple[int, str]]:
        return [(message.level, message.message) for message in get_messages(request)]

    def history(self, payment: Payment) -> list[str]:
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Payment), object_id=str(payment.pk)
        )
        return [entry.get_change_message() for entry in entries]

    def refunded(self, payment: Payment) -> bool:
        return Payment.objects.get(pk=payment.pk).refunded_at is not None


class ActionTests(RefundActionTestCase):
    def test_is_offered_as_mark_selected_payments_as_refunded_to_those_who_may_change_payments(self):
        self.assertEqual(mark_refunded_action.short_description, "Mark selected payments as refunded")
        self.assertEqual(mark_refunded_action.allowed_permissions, ["change"])

    def test_with_nothing_markable_it_warns_and_goes_back_to_the_list(self):
        order = self.order(Order.Status.PENDING)
        selected = [
            make_payment(order, "cs_open"),
            make_payment(order, "cs_expired", status=Payment.Status.EXPIRED),
            self.paid(order, "cs_refunded", refunded_at=timezone.now()),
        ]

        request, response = self.act(selected)

        self.assertIsNone(response)
        self.assertEqual(self.notices(request), [(WARNING, NONE_MARKABLE)])
        self.assertEqual(LogEntry.objects.count(), 0)


class ConfirmationPageTests(RefundActionTestCase):
    def test_renders_the_page_counting_only_the_markable_payments_and_writes_nothing(self):
        first, second = self.order(), self.order()
        markable = [self.paid(first, "cs_1"), self.paid(second, "cs_2", needs_refund=True)]
        expired = make_payment(first, "cs_3", status=Payment.Status.EXPIRED)

        request, response = self.act([*markable, expired])

        self.assertIsInstance(response, TemplateResponse)
        self.assertEqual(response.template_name, "admin/store/payment/mark_refunded_confirmation.html")
        self.assertEqual(response.context_data["title"], "Mark 2 payments as refunded")
        self.assertEqual(set(response.context_data["markable"]), set(markable))
        self.assertEqual(response.context_data["skipped"], [expired])
        self.assertIn("<h1>Mark 2 payments as refunded</h1>", response.rendered_content)
        self.assertFalse(Payment.objects.filter(refunded_at__isnull=False).exists())
        self.assertTrue(Payment.objects.get(pk=markable[1].pk).needs_refund)
        self.assertEqual(LogEntry.objects.count(), 0)
        self.assertEqual(self.notices(request), [])

    def test_one_markable_payment_is_counted_in_the_singular(self):
        _, response = self.act([self.paid(self.order(), "cs_1")])

        self.assertEqual(response.context_data["title"], "Mark 1 payment as refunded")

    def test_says_what_the_action_does_and_offers_yes_and_no(self):
        _, response = self.act([self.paid(self.order(), "cs_1")])

        page = text(response.rendered_content)
        self.assertIn("Home › Store › Payments › Mark as refunded", page)
        self.assertIn(
            "Only do this once you have refunded the whole amount in PayMongo's dashboard. "
            "The shop doesn't send refunds, and this can't be undone here.",
            page,
        )
        html = response.rendered_content
        self.assertIn('<input type="submit" value="Yes, mark as refunded">', html)
        self.assertIn('<a href="#" class="button cancel-link">No, take me back</a>', html)
        self.assertIn('<input type="hidden" name="action" value="mark_refunded_action">', html)
        self.assertIn('<input type="hidden" name="post" value="yes">', html)

    def test_lists_each_markable_payment_with_its_order_and_the_orders_status(self):
        order = self.order(Order.Status.SHIPPED)
        payment = self.paid(
            order,
            "cs_1",
            amount="1234.50",
            mode=Payment.Mode.LIVE,
            method=Payment.Method.CARD,
            provider_payment_id="pay_abc123",
        )

        _, response = self.act([payment])

        self.assertEqual(
            listed(response), [f"Order #{order.pk} (Shipped) · 1,234.50 PHP · Live · Card · pay_abc123"]
        )
        self.assertIn(
            f'<a href="/admin/store/order/{order.pk}/change/">Order #{order.pk}</a>', response.rendered_content
        )

    def test_leaves_out_a_method_and_a_reference_the_payment_doesnt_have(self):
        order = self.order()

        _, response = self.act([self.paid(order, "cs_1", provider_payment_id="")])

        self.assertEqual(listed(response), [f"Order #{order.pk} (Paid) · 30.00 PHP · Test"])

    def test_gives_each_skipped_payment_its_reason(self):
        order = self.order(Order.Status.PENDING)
        self.paid(order, "cs_1", age_minutes=4)
        make_payment(order, "cs_open", age_minutes=3)
        make_payment(order, "cs_expired", status=Payment.Status.EXPIRED, amount="32.00", age_minutes=2)
        # 10:02 in Manila.
        self.paid(order, "cs_refunded", refunded_at=datetime(2026, 12, 16, 2, 2, tzinfo=UTC), age_minutes=1)

        _, response = self.act(list(Payment.objects.filter(order=order)))

        self.assertEqual(
            listed(response),
            [
                f"Order #{order.pk} (Pending) · 30.00 PHP · Test · pay_cs_1",
                f"Order #{order.pk} · 30.00 PHP · already refunded on Dec. 16, 2026, 10:02 a.m.",
                f"Order #{order.pk} · 32.00 PHP · Expired: not paid",
                f"Order #{order.pk} · 30.00 PHP · Open: not paid",
            ],
        )
        self.assertIn("Will be skipped", text(response.rendered_content))

    def test_has_no_skipped_list_when_nothing_is_skipped(self):
        _, response = self.act([self.paid(self.order(), "cs_1")])

        self.assertNotIn("Will be skipped", text(response.rendered_content))

    def test_posts_back_only_the_markable_payments_and_never_the_whole_list(self):
        order = self.order(Order.Status.PENDING)
        markable = self.paid(order, "cs_1")
        refunded = self.paid(order, "cs_2", refunded_at=timezone.now())
        expired = make_payment(order, "cs_3", status=Payment.Status.EXPIRED)

        _, response = self.act([markable, refunded, expired])

        self.assertEqual(posted_pks(response.rendered_content), [str(markable.pk)])
        self.assertNotIn("select_across", response.rendered_content)

    def test_escapes_what_the_provider_reported(self):
        payment = self.paid(self.order(), "cs_1", provider_payment_id="pay_<b>x</b>")

        _, response = self.act([payment])

        self.assertIn("pay_&lt;b&gt;x&lt;/b&gt;", response.rendered_content)
        self.assertNotIn("<b>x</b>", response.rendered_content)


class ConfirmTests(RefundActionTestCase):
    def test_marks_the_payments_refunded_clears_their_flags_and_logs_each(self):
        first, second = self.order(Order.Status.CANCELLED), self.order(Order.Status.CANCELLED)
        payments = [self.paid(first, "cs_1", needs_refund=True), self.paid(second, "cs_2", needs_refund=True)]

        request, response = self.act(payments, confirm=True)

        self.assertIsNone(response)
        for payment in payments:
            payment.refresh_from_db()
            self.assertIsNotNone(payment.refunded_at)
            self.assertFalse(payment.needs_refund)
            self.assertEqual(payment.status, Payment.Status.PAID)
            self.assertEqual(self.history(payment), ["Marked as refunded."])
        self.assertEqual(self.notices(request), [(SUCCESS, "2 payments marked as refunded.")])

    def test_a_single_payment_is_counted_in_the_singular(self):
        request, _ = self.act([self.paid(self.order(Order.Status.CANCELLED), "cs_1")], confirm=True)

        self.assertEqual(self.notices(request), [(SUCCESS, "1 payment marked as refunded.")])

    def test_marks_only_the_posted_payments_even_when_the_queryset_is_the_whole_list(self):
        # Django passes the whole filtered list when select_across is posted. A payment paid after the page
        # loaded wasn't confirmed by anyone, and must not be recorded as refunded.
        order = self.order(Order.Status.CANCELLED)
        confirmed = self.paid(order, "cs_1")
        paid_since = self.paid(order, "cs_2")

        request, _ = self.act([confirmed], confirm=True, queryset=Payment.objects.all())

        self.assertTrue(self.refunded(confirmed))
        self.assertFalse(self.refunded(paid_since))
        self.assertEqual(self.history(paid_since), [])
        self.assertEqual(self.notices(request), [(SUCCESS, "1 payment marked as refunded.")])

    def test_a_payment_refunded_by_someone_else_meanwhile_is_skipped_and_reported(self):
        order = self.order(Order.Status.CANCELLED)
        mine = self.paid(order, "cs_1")
        theirs = self.paid(order, "cs_2")
        first = datetime(2026, 12, 16, 2, 2, tzinfo=UTC)
        mark_refunded([theirs.pk], now=first)

        request, _ = self.act([mine, theirs], confirm=True)

        self.assertTrue(self.refunded(mine))
        self.assertEqual(Payment.objects.get(pk=theirs.pk).refunded_at, first)
        self.assertEqual(self.history(theirs), [])
        self.assertEqual(
            self.notices(request),
            [(SUCCESS, "1 payment marked as refunded."), (WARNING, ONE_SKIPPED)],
        )

    def test_a_payment_that_left_a_filtered_list_meanwhile_is_still_reported_skipped(self):
        order = self.order(Order.Status.CANCELLED)
        mine = self.paid(order, "cs_1", needs_refund=True)
        theirs = self.paid(order, "cs_2", needs_refund=True)
        mark_refunded([theirs.pk])
        # The list is filtered to payments awaiting a refund, so Django's queryset no longer holds theirs.
        awaiting = Payment.objects.filter(needs_refund=True, refunded_at__isnull=True, pk__in=[mine.pk, theirs.pk])

        request, _ = self.act([mine, theirs], confirm=True, queryset=awaiting)

        self.assertTrue(self.refunded(mine))
        self.assertEqual(
            self.notices(request),
            [(SUCCESS, "1 payment marked as refunded."), (WARNING, ONE_SKIPPED)],
        )

    def test_a_confirmed_payment_that_left_the_filtered_list_is_still_marked(self):
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1", needs_refund=True)
        awaiting = Payment.objects.filter(needs_refund=True, refunded_at__isnull=True)
        # Another staff member unticked Needs refund on the order while the confirmation page was open.
        Payment.objects.filter(pk=payment.pk).update(needs_refund=False)

        request, _ = self.act([payment], confirm=True, queryset=awaiting)

        self.assertTrue(self.refunded(payment))
        self.assertEqual(self.history(payment), ["Marked as refunded."])
        self.assertEqual(self.notices(request), [(SUCCESS, "1 payment marked as refunded.")])

    def test_with_none_left_to_mark_only_the_skipped_warning_shows(self):
        order = self.order(Order.Status.CANCELLED)
        payments = [self.paid(order, "cs_1"), self.paid(order, "cs_2")]
        mark_refunded([payment.pk for payment in payments])

        request, response = self.act(payments, confirm=True)

        self.assertIsNone(response)
        self.assertEqual(self.notices(request), [(WARNING, "2 payments skipped: not paid, or already refunded.")])
        self.assertEqual(LogEntry.objects.count(), 0)

    def test_marks_no_unpaid_payment_even_when_one_is_posted(self):
        order = self.order(Order.Status.PENDING)
        open_payment = make_payment(order, "cs_open")
        expired = make_payment(order, "cs_expired", status=Payment.Status.EXPIRED)

        request, _ = self.act([open_payment, expired], confirm=True)

        self.assertFalse(Payment.objects.filter(refunded_at__isnull=False).exists())
        self.assertEqual(self.notices(request), [(WARNING, "2 payments skipped: not paid, or already refunded.")])

    def test_warns_that_a_paid_order_whose_payment_was_refunded_is_still_paid(self):
        order = self.order(Order.Status.PAID)

        request, _ = self.act([self.paid(order, "cs_1")], confirm=True)

        self.assertEqual(
            self.notices(request),
            [
                (SUCCESS, "1 payment marked as refunded."),
                (WARNING, STILL_PAID.format(order.pk)),
            ],
        )

    def test_warns_that_a_shipped_order_whose_payment_was_refunded_is_still_shipped(self):
        order = self.order(Order.Status.SHIPPED)

        request, _ = self.act([self.paid(order, "cs_1")], confirm=True)

        self.assertEqual(
            self.notices(request),
            [
                (SUCCESS, "1 payment marked as refunded."),
                (WARNING, f"Order #{order.pk} is still Shipped, but its payment has been refunded."),
            ],
        )

    def test_a_cancelled_order_gets_no_order_warning(self):
        request, _ = self.act([self.paid(self.order(Order.Status.CANCELLED), "cs_1")], confirm=True)

        self.assertEqual(self.notices(request), [(SUCCESS, "1 payment marked as refunded.")])

    def test_an_order_still_holding_another_unrefunded_paid_payment_gets_no_order_warning(self):
        order = self.order(Order.Status.PAID)
        self.paid(order, "cs_kept")

        request, _ = self.act([self.paid(order, "cs_second", needs_refund=True)], confirm=True)

        self.assertEqual(self.notices(request), [(SUCCESS, "1 payment marked as refunded.")])

    def test_an_order_with_two_payments_marked_is_warned_about_once(self):
        order = self.order(Order.Status.PAID)
        payments = [self.paid(order, "cs_1"), self.paid(order, "cs_2", needs_refund=True)]

        request, _ = self.act(payments, confirm=True)

        self.assertEqual(
            self.notices(request),
            [
                (SUCCESS, "2 payments marked as refunded."),
                (WARNING, STILL_PAID.format(order.pk)),
            ],
        )

    def test_a_refund_whose_history_entry_fails_is_not_recorded(self):
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1", needs_refund=True)

        with patch.object(self.modeladmin, "log_change", side_effect=RuntimeError("database is locked")):
            with self.assertRaises(RuntimeError):
                self.act([payment], confirm=True)

        payment.refresh_from_db()
        self.assertIsNone(payment.refunded_at)
        self.assertTrue(payment.needs_refund)


class PermissionTests(RefundActionTestCase):
    def test_staff_without_any_payment_permission_can_mark_a_payment_refunded(self):
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1")
        self.assertFalse(self.staff.has_perm("store.view_payment"))
        self.assertFalse(self.staff.has_perm("store.change_payment"))

        _, page = self.act([payment])
        self.act([payment], confirm=True)

        self.assertIsInstance(page, TemplateResponse)
        self.assertTrue(self.refunded(payment))

    def test_a_superuser_passes_the_rule(self):
        superuser = make_user()
        superuser.is_superuser = True
        superuser.save()
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1")

        self.act([payment], confirm=True, user=superuser)

        self.assertTrue(self.refunded(payment))

    def test_a_user_who_isnt_staff_is_refused_the_page_and_the_confirmation(self):
        shopper = make_user()
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1")

        with self.assertRaises(PermissionDenied):
            self.act([payment], user=shopper)
        with self.assertRaises(PermissionDenied):
            self.act([payment], confirm=True, user=shopper)

        self.assertFalse(self.refunded(payment))
        self.assertEqual(LogEntry.objects.count(), 0)

    def test_an_inactive_staff_user_is_refused(self):
        former = make_user(is_staff=True)
        former.is_active = False
        former.save()
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1")

        with self.assertRaises(PermissionDenied):
            self.act([payment], confirm=True, user=former)

        self.assertFalse(self.refunded(payment))

    def test_refuses_the_rows_of_another_model(self):
        # As if the action were added to the orders' list: their ids must never be marked as payment ids.
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1")

        for confirm in (False, True):
            with self.subTest(confirm=confirm), self.assertRaises(PermissionDenied):
                self.act([payment], confirm=confirm, queryset=Order.objects.all())

        self.assertFalse(self.refunded(payment))
        self.assertEqual(LogEntry.objects.count(), 0)


class ThroughTheAdminTests(RefundActionTestCase):
    """Through Django's own changelist view, as a superuser: the plain ModelAdmin here offers the action only to
    users with change permission."""

    def setUp(self):
        super().setUp()
        superuser = make_user(is_staff=True)
        superuser.is_superuser = True
        superuser.save()
        self.client.force_login(superuser)

    def test_selecting_confirming_and_going_back_to_the_filtered_list(self):
        payment = self.paid(self.order(Order.Status.CANCELLED), "cs_1", needs_refund=True)
        selected = {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [payment.pk], "index": 0}

        page = self.client.post(f"{CHANGELIST}?status__exact=paid", selected)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(self.refunded(payment))
        confirmed = self.client.post(
            f"{CHANGELIST}?status__exact=paid",
            {ACTION_CHECKBOX_NAME: posted_pks(page.content.decode()), "action": "mark_refunded_action", "post": "yes"},
        )

        self.assertRedirects(confirmed, f"{CHANGELIST}?status__exact=paid", fetch_redirect_response=False)
        payment.refresh_from_db()
        self.assertIsNotNone(payment.refunded_at)
        self.assertFalse(payment.needs_refund)

    def test_a_confirmation_posting_select_across_marks_only_the_confirmed_payments(self):
        order = self.order(Order.Status.CANCELLED)
        confirmed = self.paid(order, "cs_1")
        open_then = make_payment(order, "cs_2")
        page = self.client.post(
            CHANGELIST, {"action": "mark_refunded_action", ACTION_CHECKBOX_NAME: [confirmed.pk], "index": 0}
        )
        # Paid after the page loaded, so on the list too by the time staff confirm.
        Payment.objects.filter(pk=open_then.pk).update(status=Payment.Status.PAID)

        self.client.post(
            CHANGELIST,
            {
                ACTION_CHECKBOX_NAME: posted_pks(page.content.decode()),
                "action": "mark_refunded_action",
                "post": "yes",
                "select_across": "1",
            },
        )

        self.assertTrue(self.refunded(confirmed))
        self.assertFalse(self.refunded(open_then))
