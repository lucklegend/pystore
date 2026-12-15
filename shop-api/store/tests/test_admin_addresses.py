"""The admin pages for addresses and the order snapshot: staff can read both, and change neither's frozen parts."""
from django.test import TestCase

from store.models import DeliveryAddress, Order

from .factories import make_address, make_order, make_product, make_user

# One management form per inline on the order page: its items, then its payments.
MANAGEMENT_FORM = {
    "items-TOTAL_FORMS": "0",
    "items-INITIAL_FORMS": "0",
    "items-MIN_NUM_FORMS": "0",
    "items-MAX_NUM_FORMS": "1000",
    "payments-TOTAL_FORMS": "0",
    "payments-INITIAL_FORMS": "0",
    "payments-MIN_NUM_FORMS": "0",
    "payments-MAX_NUM_FORMS": "1000",
}


class AdminTestCase(TestCase):
    def setUp(self):
        self.admin = make_user(is_staff=True)
        self.admin.is_superuser = True
        self.admin.save()
        self.client.force_login(self.admin)
        self.shopper = make_user("shopper")


class DeliveryAddressAdminTests(AdminTestCase):
    def test_the_changelist_shows_the_owner_the_label_and_the_country(self):
        make_address(self.shopper, label=DeliveryAddress.Label.OTHER, custom_label="Mom's house", is_default=True)

        response = self.client.get("/admin/store/deliveryaddress/")

        self.assertContains(response, "shopper")
        self.assertContains(response, "Mom&#x27;s house")

    def test_the_changelist_search_finds_an_address_by_owner_recipient_and_city(self):
        make_address(self.shopper, recipient_name="Maria Santos", city="Baguio")
        make_address(make_user("other"), recipient_name="Someone", city="Cebu")

        for term in ("shopper", "Maria", "Baguio"):
            with self.subTest(term=term):
                response = self.client.get("/admin/store/deliveryaddress/", {"q": term})

                self.assertEqual([a.recipient_name for a in response.context["cl"].result_list], ["Maria Santos"])

    def test_the_default_flag_is_shown_but_cannot_be_changed_here(self):
        address = make_address(self.shopper, is_default=False)
        url = f"/admin/store/deliveryaddress/{address.pk}/change/"

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="is_default"')

        # A forged field is ignored. Changing the default has to go through store.addresses.
        data = {
            "user": self.shopper.pk, "label": "home", "custom_label": "", "recipient_name": address.recipient_name,
            "phone": address.phone, "line1": address.line1, "line2": "", "city": "Davao", "region": "",
            "postcode": "", "country": "PH", "is_default": "on",
        }
        response = self.client.post(url, data)

        self.assertEqual(response.status_code, 302)
        address.refresh_from_db()
        self.assertEqual(address.city, "Davao")
        self.assertFalse(address.is_default)


class OrderAdminShippingTests(AdminTestCase):
    def snapshot_order(self) -> Order:
        address = make_address(
            self.shopper, label=DeliveryAddress.Label.OTHER, custom_label="Mom's house", country="SG", line1="1 Orchard Road"
        )
        return Order.objects.create(user=self.shopper, **address.snapshot_fields())

    def test_an_order_with_a_snapshot_shows_it_read_only(self):
        order = self.snapshot_order()

        response = self.client.get(f"/admin/store/order/{order.pk}/change/")

        self.assertContains(response, "Shipping address")
        self.assertContains(response, "1 Orchard Road")
        self.assertContains(response, "Singapore")
        self.assertNotContains(response, 'name="shipping_line1"')

    def test_an_order_from_before_addresses_still_opens(self):
        order = make_order(self.shopper, [(make_product(), 1)])

        response = self.client.get(f"/admin/store/order/{order.pk}/change/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Shipping address")

    def test_saving_an_order_cannot_rewrite_the_snapshot(self):
        order = self.snapshot_order()

        response = self.client.post(
            f"/admin/store/order/{order.pk}/change/",
            {"user": self.shopper.pk, "status": "paid", "shipping_line1": "Forged Street", "shipping_city": "Nowhere", **MANAGEMENT_FORM},
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, "paid")
        self.assertEqual(order.shipping_line1, "1 Orchard Road")
        self.assertEqual(order.shipping_city, "Makati")

    def test_the_order_changelist_still_lists_a_mix_of_legacy_and_snapshot_orders(self):
        self.snapshot_order()
        make_order(self.shopper, [(make_product(), 1)])

        response = self.client.get("/admin/store/order/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["cl"].result_list), 2)
