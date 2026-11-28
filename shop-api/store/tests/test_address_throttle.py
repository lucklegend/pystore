"""The `addresses` write throttle, across every write verb and beside order placement."""
from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle

from store.models import DeliveryAddress, Order

from .factories import make_address, make_product, make_user
from .test_views_addresses import ADDRESSES, address_url, payload
from .test_views_orders import ORDERS


def writes_allowed_per_window() -> int:
    allowed, _ = ScopedRateThrottle().parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["addresses"])
    return allowed


class AddressWriteThrottleTests(APITestCase):
    def setUp(self):
        cache.clear()  # the throttle's history lives in the cache and would carry over between tests
        self.user = make_user()
        self.client.force_authenticate(self.user)

    def use_up_the_window(self) -> None:
        address = make_address(self.user)
        for _ in range(writes_allowed_per_window()):
            self.client.patch(address_url(address.pk), {"city": "Cebu"}, format="json")

    def test_the_rate_is_30_writes_a_minute(self):
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["addresses"], "30/min")

    def test_every_write_verb_is_refused_once_the_window_is_used_and_changes_nothing(self):
        self.use_up_the_window()
        target = DeliveryAddress.objects.get()
        before = (target.city, target.is_default)

        responses = {
            "POST": self.client.post(ADDRESSES, payload(), format="json"),
            "PUT": self.client.put(address_url(target.pk), payload(city="Davao"), format="json"),
            "PATCH": self.client.patch(address_url(target.pk), {"city": "Davao"}, format="json"),
            "DELETE": self.client.delete(address_url(target.pk)),
        }

        for verb, response in responses.items():
            with self.subTest(verb):
                self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        target.refresh_from_db()
        self.assertEqual((target.city, target.is_default), before)
        self.assertEqual(DeliveryAddress.objects.count(), 1)

    def test_placing_an_order_is_not_counted_against_the_address_writes(self):
        address = make_address(self.user)
        product = make_product(stock=100)
        body = {"items": [{"product": product.pk, "quantity": 1}], "delivery_address": address.pk}
        for _ in range(writes_allowed_per_window() + 1):
            self.assertEqual(self.client.post(ORDERS, body, format="json").status_code, status.HTTP_201_CREATED)

        self.assertEqual(self.client.patch(address_url(address.pk), {"city": "Cebu"}, format="json").status_code, 200)
        self.assertEqual(Order.objects.count(), writes_allowed_per_window() + 1)

    def test_a_refused_write_does_not_stop_the_user_reading_or_ordering(self):
        self.use_up_the_window()
        address = DeliveryAddress.objects.get()
        product = make_product(stock=5)

        listing = self.client.get(ADDRESSES)
        order = self.client.post(
            ORDERS, {"items": [{"product": product.pk, "quantity": 1}], "delivery_address": address.pk}, format="json"
        )

        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(order.status_code, status.HTTP_201_CREATED)
