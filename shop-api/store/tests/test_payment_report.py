"""payment_totals: the Payments report's money, per mode and currency."""
from datetime import timedelta
from decimal import Decimal

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone

from store.models import Payment
from store.payment_report import payment_totals

from .factories import make_order, make_payment, make_product, make_user

PAID = Payment.Status.PAID


class PaymentTotalsTests(TestCase):
    def setUp(self) -> None:
        self.order = make_order(make_user("shopper"), [(make_product(), 1)])
        self.count = 0

    def payment(self, amount: str, **overrides) -> Payment:
        self.count += 1
        fields = {"status": PAID, "amount": Decimal(amount)} | overrides
        return make_payment(self.order, f"cs_{self.count}", **fields)

    def totals(self):
        return payment_totals(Payment.objects.all())

    def test_an_empty_queryset_gives_no_rows(self) -> None:
        self.assertEqual(self.totals(), [])

    def test_open_and_expired_payments_are_ignored(self) -> None:
        self.payment("10.00", status=Payment.Status.OPEN)
        self.payment("20.00", status=Payment.Status.EXPIRED)
        self.assertEqual(self.totals(), [])

    def test_there_is_one_row_per_mode_and_currency_live_first(self) -> None:
        self.payment("1.00", mode=Payment.Mode.TEST)
        self.payment("2.00", currency="SGD", mode=Payment.Mode.LIVE)
        self.payment("3.00", mode=Payment.Mode.LIVE)
        self.payment("4.00", mode=Payment.Mode.TEST, currency="SGD")
        rows = [(total.mode, total.currency, total.received) for total in self.totals()]
        self.assertEqual(rows, [
            ("live", "PHP", Decimal("3.00")),
            ("live", "SGD", Decimal("2.00")),
            ("test", "PHP", Decimal("1.00")),
            ("test", "SGD", Decimal("4.00")),
        ])

    def test_the_mode_label_is_plain(self) -> None:
        self.payment("1.00", mode=Payment.Mode.TEST)
        self.payment("1.00", mode=Payment.Mode.LIVE)
        self.assertEqual([total.mode_label for total in self.totals()], ["Live", "Test"])

    def test_refunded_and_awaiting_refund_sums_counts_and_net(self) -> None:
        self.payment("100.00")
        self.payment("50.50", refunded_at=timezone.now())
        self.payment("25.25", needs_refund=True)
        self.payment("5.00", needs_refund=True, refunded_at=timezone.now())
        (total,) = self.totals()
        self.assertEqual((total.received_count, total.received), (4, Decimal("180.75")))
        self.assertEqual((total.refunded_count, total.refunded), (2, Decimal("55.50")))
        # A payment already refunded isn't awaiting one, whatever its flag says.
        self.assertEqual((total.awaiting_refund_count, total.awaiting_refund), (1, Decimal("25.25")))
        self.assertEqual(total.net, Decimal("125.25"))

    def test_a_row_with_nothing_refunded_shows_zero_not_none(self) -> None:
        self.payment("10.00")
        (total,) = self.totals()
        self.assertEqual((total.refunded_count, total.refunded), (0, Decimal("0.00")))
        self.assertEqual((total.awaiting_refund_count, total.awaiting_refund), (0, Decimal("0.00")))

    def test_payments_made_at_different_times_still_make_one_row(self) -> None:
        self.payment("1.00", age_minutes=30)
        self.payment("2.00", age_minutes=20)
        self.payment("3.00", age_minutes=10)
        (total,) = self.totals()
        self.assertEqual((total.received_count, total.received), (3, Decimal("6.00")))

    def test_a_filtered_queryset_is_respected(self) -> None:
        self.payment("1.00", mode=Payment.Mode.TEST)
        self.payment("2.00", mode=Payment.Mode.LIVE)
        (total,) = payment_totals(Payment.objects.filter(mode=Payment.Mode.LIVE))
        self.assertEqual((total.mode, total.received), ("live", Decimal("2.00")))

    def test_it_takes_one_query(self) -> None:
        self.payment("1.00")
        self.payment("2.00", mode=Payment.Mode.LIVE, refunded_at=timezone.now() - timedelta(days=1))
        with self.assertNumQueries(1):
            self.totals()


class TotalsAdmin(admin.ModelAdmin):
    """Feeds the list template the way PaymentAdmin will."""

    change_list_template = "admin/store/payment/change_list.html"

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        response.context_data["payment_totals"] = payment_totals(response.context_data["cl"].queryset)
        return response


site = admin.AdminSite(name="totals_test")
site.register(Payment, TotalsAdmin)
urlpatterns = [path("totals-admin/", site.urls)]
LIST_URL = "/totals-admin/store/payment/"


@override_settings(ROOT_URLCONF=__name__)
class TotalsTemplateTests(TestCase):
    def setUp(self) -> None:
        self.order = make_order(make_user("shopper"), [(make_product(), 1)])
        self.client.force_login(make_user("boss", is_staff=True))
        get_user_model().objects.filter(username="boss").update(is_superuser=True)

    def test_totals_render_per_mode_with_money_formatting_and_the_test_warning(self) -> None:
        make_payment(self.order, "cs_a", status=PAID, amount=Decimal("12480.00"), mode=Payment.Mode.LIVE, refunded_at=timezone.now())
        make_payment(self.order, "cs_b", status=PAID, amount=Decimal("5.00"))
        html = self.client.get(LIST_URL).content.decode()
        self.assertIn("Totals for this list", html)
        self.assertIn("Live, PHP", html)
        self.assertIn("Test, PHP", html)
        self.assertEqual(html.count("No real money"), 1)
        self.assertIn("12,480.00 PHP", html)
        self.assertIn("1 payment<", html)
        self.assertLess(html.index("Live, PHP"), html.index("Test, PHP"))

    def test_the_totals_follow_the_filter_and_the_list_still_renders(self) -> None:
        make_payment(self.order, "cs_a", status=PAID, amount=Decimal("12480.00"), mode=Payment.Mode.LIVE)
        make_payment(self.order, "cs_b", status=PAID, amount=Decimal("5.00"))
        html = self.client.get(LIST_URL, {"mode__exact": "live"}).content.decode()
        self.assertIn("Live, PHP", html)
        self.assertNotIn("Test, PHP", html)
        self.assertIn("cs_a", html)

    def test_an_empty_list_says_so_instead_of_showing_a_table(self) -> None:
        make_payment(self.order, "cs_open")
        html = self.client.get(LIST_URL).content.decode()
        self.assertIn("No paid payments in this list.", html)
        self.assertNotIn("payment-totals-scroll\">", html)
