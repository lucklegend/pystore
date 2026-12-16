from decimal import Decimal

from django.test import SimpleTestCase
from django.utils.safestring import SafeString

from storefront.templatetags.shop_format import local_datetime, money, payment_method


class MoneyTests(SimpleTestCase):
    def test_formats_pesos_with_grouping_and_two_decimals(self):
        for value, shown in (("1234.5", "₱1,234.50"), (Decimal("0"), "₱0.00"), (7, "₱7.00"), ("-3", "-₱3.00")):
            with self.subTest(value=value):
                self.assertEqual(money(value), shown)

    def test_rounds_half_up_at_the_centavo(self):
        self.assertEqual(money("0.005"), "₱0.01")

    def test_nothing_is_a_dash_and_junk_is_left_alone(self):
        self.assertEqual(money(None), "—")
        self.assertEqual(money(""), "—")
        self.assertEqual(money("abc"), "abc")
        self.assertEqual(money("NaN"), "NaN")

    def test_a_number_too_large_to_round_is_left_alone(self):
        self.assertEqual(money("1e26"), "1e26")
        self.assertEqual(money("1e30"), "1e30")

    def test_the_largest_and_smallest_amounts_still_format(self):
        self.assertEqual(money("99999999.99"), "₱99,999,999.99")
        self.assertEqual(money("-0.004"), "₱0.00")


class LocalDatetimeTests(SimpleTestCase):
    def test_shows_manila_time_and_keeps_the_instant_machine_readable(self):
        self.assertEqual(
            local_datetime("2026-12-13T16:30:00Z"),
            '<time datetime="2026-12-13T16:30:00Z">14 Dec 2026, 12:30 AM</time>',
        )

    def test_a_value_that_is_not_a_time_is_returned_as_it_came(self):
        self.assertEqual(local_datetime("soon"), "soon")

    def test_no_value_is_empty(self):
        self.assertEqual(local_datetime(None), "")

    def test_an_unparseable_value_is_not_marked_safe_so_the_template_escapes_it(self):
        self.assertNotIsInstance(local_datetime("<script>"), SafeString)


class PaymentMethodTests(SimpleTestCase):
    def test_names_each_method_for_the_shopper(self):
        self.assertEqual([payment_method(m) for m in ("card", "gcash", "paymaya")], ["card", "GCash", "Maya"])

    def test_blank_or_unknown_is_empty(self):
        self.assertEqual([payment_method(m) for m in ("", None, "bitcoin")], ["", "", ""])
