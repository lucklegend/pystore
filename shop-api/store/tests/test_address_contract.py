"""The address and order API as shop-web uses it, end to end over HTTP.

The key sets below are the contract shop-web's helpers and templates are written against
(shop-web/storefront/tests/test_address_contract.py holds the same two literals).
"""
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase

from store.models import DeliveryAddress, Order

from .factories import make_address, make_order, make_product, make_user
from .test_views_addresses import ADDRESSES, address_url, default_ids, payload
from .test_views_orders import ORDERS, cancel_url, order_url

ADDRESS_KEYS = {
    "id", "label", "custom_label", "label_display", "is_default", "recipient_name", "phone", "line1", "line2",
    "city", "region", "postcode", "country", "country_display", "created_at", "updated_at",
}
SHIPPING_KEYS = {
    "label", "custom_label", "label_display", "recipient_name", "phone", "line1", "line2", "city", "region",
    "postcode", "country", "country_display",
}


class AddressClientTestCase(APITestCase):
    def setUp(self):
        cache.clear()  # the write throttle's history lives in the cache and would carry over between tests
        self.user = make_user()
        self.client.force_authenticate(self.user)

    def save_address(self, **overrides) -> dict:
        response = self.client.post(ADDRESSES, payload(**overrides), format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        return response.data

    def place_order(self, address_id: int, product=None) -> dict:
        product = product or make_product(stock=5)
        body = {"items": [{"product": product.pk, "quantity": 1}], "delivery_address": address_id}
        response = self.client.post(ORDERS, body, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        return response.data


class ContractShapeTests(AddressClientTestCase):
    def test_a_saved_address_and_its_snapshot_have_the_keys_shop_web_expects(self):
        saved = self.save_address()
        placed = self.place_order(saved["id"])

        self.assertEqual(set(saved), ADDRESS_KEYS)
        self.assertEqual(set(placed["shipping_address"]), SHIPPING_KEYS)

    def test_the_snapshot_reads_like_the_address_it_was_taken_from(self):
        saved = self.save_address(
            label="other", custom_label="Mom's house", line2="Unit 4", region="Central", postcode="0188", country="SG"
        )

        shipping = self.place_order(saved["id"])["shipping_address"]

        self.assertEqual(shipping, {key: saved[key] for key in SHIPPING_KEYS})
        self.assertEqual(shipping["label_display"], "Mom's house")
        self.assertEqual(shipping["country_display"], "Singapore")

    def test_every_order_endpoint_carries_the_key_and_it_is_null_for_a_legacy_order(self):
        legacy = make_order(self.user, [(make_product(), 1)])
        placed = self.place_order(self.save_address()["id"])

        listing = self.client.get(ORDERS)

        by_id = {order["id"]: order for order in listing.data["results"]}
        self.assertIsNone(by_id[legacy.pk]["shipping_address"])
        self.assertEqual(set(by_id[placed["id"]]["shipping_address"]), SHIPPING_KEYS)
        self.assertEqual(by_id[placed["id"]]["shipping_address"], placed["shipping_address"])

    def test_cancelling_keeps_the_address_on_the_order(self):
        placed = self.place_order(self.save_address()["id"])

        cancelled = self.client.post(cancel_url(placed["id"]))

        self.assertEqual(cancelled.status_code, status.HTTP_200_OK)
        self.assertEqual(cancelled.data["status"], "cancelled")
        self.assertEqual(cancelled.data["shipping_address"], placed["shipping_address"])


class SnapshotOverHttpTests(AddressClientTestCase):
    def test_an_order_keeps_the_address_it_shipped_to_through_every_edit_and_the_delete(self):
        saved = self.save_address(label="other", custom_label="Mom's house", country="SG", city="Singapore")
        placed = self.place_order(saved["id"])
        frozen = placed["shipping_address"]

        put = self.client.put(
            address_url(saved["id"]), payload(label="office", city="Cebu", line1="9 New Road", country="PH"), format="json"
        )
        patch = self.client.patch(address_url(saved["id"]), {"recipient_name": "Someone Else"}, format="json")
        after_edits = self.client.get(order_url(placed["id"]))
        deleted = self.client.delete(address_url(saved["id"]))
        after_delete = self.client.get(order_url(placed["id"]))

        self.assertEqual(put.status_code, status.HTTP_200_OK)
        self.assertEqual(patch.status_code, status.HTTP_200_OK)
        self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(after_edits.data["shipping_address"], frozen)
        self.assertEqual(after_delete.data["shipping_address"], frozen)
        self.assertEqual(frozen["label_display"], "Mom's house")
        self.assertEqual(frozen["country_display"], "Singapore")

    def test_ordering_to_a_deleted_address_is_refused_like_any_other_unknown_id(self):
        saved = self.save_address()
        self.client.delete(address_url(saved["id"]))
        product = make_product(stock=5)

        response = self.client.post(
            ORDERS,
            {"items": [{"product": product.pk, "quantity": 1}], "delivery_address": saved["id"]},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json(), {"delivery_address": ["Choose one of your delivery addresses."]})
        self.assertFalse(Order.objects.exists())


class DefaultOverHttpTests(AddressClientTestCase):
    def test_posting_a_new_default_moves_it_and_never_touches_another_users_default(self):
        neighbour = make_user()
        neighbours_default = make_address(neighbour, is_default=True)
        first = self.save_address()
        second = self.save_address(is_default=True)

        self.assertTrue(first["is_default"])
        self.assertTrue(second["is_default"])
        self.assertEqual(default_ids(self.user), [second["id"]])
        neighbours_default.refresh_from_db()
        self.assertTrue(neighbours_default.is_default)

    def test_putting_is_default_on_a_non_default_moves_the_default(self):
        first = self.save_address()
        second = self.save_address()

        response = self.client.put(address_url(second["id"]), payload(is_default=True), format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(default_ids(self.user), [second["id"]])
        self.assertFalse(DeliveryAddress.objects.get(pk=first["id"]).is_default)

    def test_with_no_default_the_list_puts_the_most_recently_saved_address_first(self):
        # shop-web preselects the first listed address when there is no default.
        older = self.save_address(city="Older")
        newer = self.save_address(city="Newer")
        self.client.patch(address_url(older["id"]), {"is_default": False}, format="json")
        self.assertEqual(default_ids(self.user), [])

        listing = self.client.get(ADDRESSES)
        self.assertEqual([item["id"] for item in listing.data], [older["id"], newer["id"]])

        self.client.patch(address_url(newer["id"]), {"city": "Newer, edited"}, format="json")
        listing = self.client.get(ADDRESSES)
        self.assertEqual([item["id"] for item in listing.data], [newer["id"], older["id"]])


class FieldLimitTests(AddressClientTestCase):
    """SQLite does not enforce column lengths, so the API has to or an oversized value saves silently."""

    LIMITS = {"recipient_name": 100, "line1": 200, "line2": 200, "city": 100, "region": 100, "postcode": 20}

    def test_a_value_one_past_its_limit_is_a_400_on_that_field(self):
        for field, limit in self.LIMITS.items():
            with self.subTest(field=field):
                response = self.client.post(ADDRESSES, payload(**{field: "x" * (limit + 1)}), format="json")

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertFalse(DeliveryAddress.objects.exists())

    def test_a_phone_past_20_characters_is_a_400(self):
        response = self.client.post(ADDRESSES, payload(phone="+" + "9" * 20), format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("phone", response.data)
        self.assertFalse(DeliveryAddress.objects.exists())

    def test_values_exactly_at_their_limits_save(self):
        body = {field: "x" * limit for field, limit in self.LIMITS.items()}

        saved = self.save_address(**body, phone="9" * 20, custom_label="y" * 50, label="other")

        for field, limit in self.LIMITS.items():
            self.assertEqual(len(saved[field]), limit)
        self.assertEqual(saved["label_display"], "y" * 50)

    def test_a_required_field_of_only_spaces_is_treated_as_missing(self):
        for field in ("recipient_name", "phone", "line1", "city"):
            with self.subTest(field=field):
                response = self.client.post(ADDRESSES, payload(**{field: "   "}), format="json")

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertFalse(DeliveryAddress.objects.exists())

    def test_surrounding_spaces_are_trimmed_before_saving(self):
        saved = self.save_address(recipient_name="  Ana Reyes  ", city=" Cebu ")

        self.assertEqual((saved["recipient_name"], saved["city"]), ("Ana Reyes", "Cebu"))
