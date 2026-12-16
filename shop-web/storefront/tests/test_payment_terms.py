from decimal import Decimal
from unittest.mock import Mock

from django.core.cache.backends.locmem import LocMemCache
from django.test import SimpleTestCase, override_settings

from storefront.api import ApiError
from storefront.payment_terms import PAYMENT_TERMS_CACHE_KEY, PaymentTerms, payment_terms

ON = {"enabled": True, "currency": "PHP", "minimum_total": "20.00"}
OFF = {"enabled": False, "currency": "PHP", "minimum_total": None}


class PaymentTermsTests(SimpleTestCase):
    def setUp(self):
        self.cache = LocMemCache("payment-terms-tests", {})
        self.cache.clear()
        self.addCleanup(self.cache.clear)
        self.api = Mock()

    def test_a_minimum_is_read_as_a_decimal(self):
        self.api.payment_terms.return_value = ON

        self.assertEqual(payment_terms(self.api, self.cache), PaymentTerms(True, Decimal("20.00")))

    def test_payment_off_has_no_minimum(self):
        self.api.payment_terms.return_value = OFF

        self.assertEqual(payment_terms(self.api, self.cache), PaymentTerms(False, None))

    def test_the_second_call_is_served_from_the_cache(self):
        self.api.payment_terms.return_value = ON

        payment_terms(self.api, self.cache)
        second = payment_terms(self.api, self.cache)

        self.api.payment_terms.assert_called_once_with()
        self.assertEqual(second, PaymentTerms(True, Decimal("20.00")))

    @override_settings(CMS_CACHE_SECONDS=0)
    def test_the_ttl_is_read_from_settings_at_call_time(self):
        self.api.payment_terms.return_value = ON

        payment_terms(self.api, self.cache)
        payment_terms(self.api, self.cache)

        self.assertEqual(self.api.payment_terms.call_count, 2)

    def test_an_api_error_returns_none_and_is_not_cached(self):
        self.api.payment_terms.side_effect = [ApiError(503, {}), ON]

        self.assertIsNone(payment_terms(self.api, self.cache))
        self.assertIsNone(self.cache.get(PAYMENT_TERMS_CACHE_KEY))

        self.assertEqual(payment_terms(self.api, self.cache), PaymentTerms(True, Decimal("20.00")))

    def test_a_malformed_payload_returns_none_and_is_not_cached(self):
        payloads = [
            {"enabled": True, "currency": "PHP", "minimum_total": "abc"},
            {"enabled": True, "currency": "PHP", "minimum_total": "NaN"},
            {"enabled": True, "currency": "PHP", "minimum_total": 20},
            {"enabled": True, "currency": "PHP"},
            {"currency": "PHP", "minimum_total": "20.00"},
            {"enabled": "yes", "currency": "PHP", "minimum_total": "20.00"},
            ["not", "a", "dict"],
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.api.payment_terms.return_value = payload

                self.assertIsNone(payment_terms(self.api, self.cache))
                self.assertIsNone(self.cache.get(PAYMENT_TERMS_CACHE_KEY))

    def test_a_malformed_cached_value_is_ignored_and_asked_for_again(self):
        self.cache.set(PAYMENT_TERMS_CACHE_KEY, {"enabled": True, "minimum_total": "abc"}, 60)
        self.api.payment_terms.return_value = ON

        self.assertEqual(payment_terms(self.api, self.cache), PaymentTerms(True, Decimal("20.00")))
        self.api.payment_terms.assert_called_once_with()
