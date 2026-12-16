"""GET /api/payments/terms/: what shop-web reads to learn whether payment is on and the minimum it sets."""
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

URL = "/api/payments/terms/"


class PaymentTermsTests(APITestCase):
    @override_settings(PAYMONGO_SECRET_KEY="sk_test_unit_test_key")
    def test_payment_on_gives_the_minimum_to_anonymous_callers(self):
        response = self.client.get(URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"enabled": True, "currency": "PHP", "minimum_total": "20.00"})
        self.assertNotIn("sk_test", response.content.decode())

    @override_settings(PAYMONGO_SECRET_KEY="")
    def test_payment_off_has_no_minimum(self):
        response = self.client.get(URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"enabled": False, "currency": "PHP", "minimum_total": None})

    @override_settings(PAYMONGO_SECRET_KEY="sk_test_unit_test_key")
    def test_only_get_is_allowed(self):
        for method in (self.client.post, self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(URL).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
