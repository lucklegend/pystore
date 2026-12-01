"""What shop-web relies on from the address API, and how the pages hold up around it.

ADDRESS_KEYS and SHIPPING_KEYS are the same two literals shop-api's
store/tests/test_address_contract.py checks its real responses against, so the two projects
cannot drift apart without one of the suites failing.
"""
from django.template.loader import render_to_string

from storefront.api import ApiError

from .helpers import StorefrontTestCase, address, order, page, product

ADDRESS_KEYS = {
    "id", "label", "custom_label", "label_display", "is_default", "recipient_name", "phone", "line1", "line2",
    "city", "region", "postcode", "country", "country_display", "created_at", "updated_at",
}
SHIPPING_KEYS = {
    "label", "custom_label", "label_display", "recipient_name", "phone", "line1", "line2", "city", "region",
    "postcode", "country", "country_display",
}
FULL = {
    "label": "other", "custom_label": "Mom's house", "label_display": "Mom's house", "recipient_name": "Maria Santos",
    "phone": "+63 917 000 1111", "line1": "7 Burgos Street", "line2": "Unit 4B", "city": "Baguio", "region": "Benguet",
    "postcode": "2600", "country": "SG", "country_display": "Singapore",
}


def shipping(**overrides) -> dict:
    return {**FULL, **overrides}


class HelperContractTests(StorefrontTestCase):
    def test_the_test_builders_match_the_keys_shop_api_sends(self):
        self.assertEqual(set(address()), ADDRESS_KEYS)
        self.assertEqual(set(shipping()), SHIPPING_KEYS)
        self.assertIn("shipping_address", order())


class PartialsContractTests(StorefrontTestCase):
    """Every key of the contract shows up in the shared partials, for a saved address and for a snapshot."""

    def test_a_saved_address_renders_every_part_and_the_country_name_not_the_code(self):
        html = render_to_string("storefront/_address.html", {"address": address(1, **FULL)})
        heading = render_to_string("storefront/_address_heading.html", {"address": address(1, **FULL, is_default=True)})

        for text in ("Maria Santos", "7 Burgos Street", "Unit 4B", "Baguio", "Benguet", "2600", "Singapore", "+63 917 000 1111"):
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertNotIn(">SG<", html)
        self.assertNotIn("SG", html.replace("Singapore", ""))
        self.assertIn("Mom&#x27;s house", heading)
        self.assertIn('class="badge">Default<', heading)

    def test_a_snapshot_renders_the_same_way_and_never_shows_a_default_badge(self):
        html = render_to_string("storefront/_address.html", {"address": shipping()})
        heading = render_to_string("storefront/_address_heading.html", {"address": shipping(), "snapshot": True})
        flagged = render_to_string(
            "storefront/_address_heading.html", {"address": address(1, **FULL, is_default=True), "snapshot": True}
        )

        self.assertIn("Unit 4B", html)
        self.assertIn("Singapore", html)
        self.assertIn("Mom&#x27;s house", heading)
        self.assertNotIn("Default", heading)
        self.assertNotIn("Default", flagged)

    def test_optional_parts_are_left_out_when_blank(self):
        html = render_to_string(
            "storefront/_address.html", {"address": shipping(line2="", region="", postcode="")}
        )

        self.assertIn("Baguio<br>", html)
        self.assertNotIn(", ", html.split("Baguio")[1].split("<br>")[0])


class AddressTextIsEscapedTests(StorefrontTestCase):
    """Address fields are free text typed by the shopper. They must never reach a page as markup."""

    SCRIPT = "<script>alert(1)</script>"

    def hostile(self, **overrides) -> dict:
        return address(
            1,
            label="other",
            label_display=self.SCRIPT,
            custom_label=self.SCRIPT,
            recipient_name=self.SCRIPT,
            line1=self.SCRIPT,
            line2=self.SCRIPT,
            city=self.SCRIPT,
            region=self.SCRIPT,
            postcode=self.SCRIPT,
            phone=self.SCRIPT,
            is_default=True,
            **overrides,
        )

    def assert_escaped(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.SCRIPT)
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")

    def test_the_address_list(self):
        self.log_in()
        self.api.list_addresses.return_value = [self.hostile()]

        self.assert_escaped(self.client.get("/account/addresses/"))

    def test_the_delete_confirmation(self):
        self.log_in()
        self.api.get_address.return_value = self.hostile()

        self.assert_escaped(self.client.get("/account/addresses/1/delete/"))

    def test_the_cart_picker(self):
        self.log_in()
        self.fill_cart({1: 1})
        self.api.list_products.return_value = page([product(1)])
        self.api.list_addresses.return_value = [self.hostile()]

        self.assert_escaped(self.client.get("/shop/cart/"))

    def test_the_order_detail(self):
        self.log_in()
        frozen = {key: value for key, value in self.hostile().items() if key in SHIPPING_KEYS}
        self.api.get_order.return_value = order(7, shipping_address=frozen)

        self.assert_escaped(self.client.get("/shop/orders/7/"))


class NavigationTests(StorefrontTestCase):
    LINK = 'href="/account/addresses/">Addresses</a>'

    def test_logged_in_shoppers_and_staff_see_the_link(self):
        from .helpers import CUSTOMER, STAFF

        for user in (CUSTOMER, STAFF):
            with self.subTest(user=user["username"]):
                self.log_in(user)

                self.assertContains(self.client.get("/shop/"), self.LINK)

    def test_visitors_do_not(self):
        self.assertNotContains(self.client.get("/shop/"), self.LINK)


class CheckoutAddressIdTests(StorefrontTestCase):
    def setUp(self):
        super().setUp()
        self.log_in()
        self.fill_cart({1: 1})

    def test_values_that_are_not_a_plain_id_never_reach_the_api(self):
        for raw in ("5.0", " 5", "5 ", "+5", "0x5", "five", "5,6"):
            with self.subTest(raw=raw):
                response = self.client.post("/shop/checkout/", {"delivery_address": raw})

                self.assertEqual(response.status_code, 302)
                self.assertIn("Choose a delivery address.", self.messages(response))
        self.api.create_order.assert_not_called()
        self.assertEqual(self.cart(), {1: 1})

    def test_a_digit_string_longer_than_python_will_convert_is_not_a_server_error(self):
        # int() refuses more than 4300 digits. A forged form field must get the same flash as any other bad id.
        response = self.client.post("/shop/checkout/", {"delivery_address": "9" * 5000})

        self.assertRedirects(response, "/shop/cart/", fetch_redirect_response=False)
        self.assertIn("Choose a delivery address.", self.messages(response))
        self.api.create_order.assert_not_called()
        self.assertEqual(self.cart(), {1: 1})

    def test_a_huge_but_plain_number_is_left_to_the_api_to_refuse(self):
        self.api.create_order.side_effect = ApiError(
            400, {"delivery_address": ["Choose one of your delivery addresses."]}
        )

        response = self.client.post("/shop/checkout/", {"delivery_address": "9" * 30})

        self.assertRedirects(response, "/shop/cart/", fetch_redirect_response=False)
        self.api.create_order.assert_called_once_with({1: 1}, int("9" * 30))
        self.assertIn("Choose one of your delivery addresses.", self.messages(response))


class OutageTests(StorefrontTestCase):
    """The country list and the address list sit on the cart and every address form, so their outage is theirs to show."""

    def setUp(self):
        super().setUp()
        self.log_in()
        self.fill_cart({1: 1})
        self.api.list_products.return_value = page([product(1)])

    def test_a_country_outage_shows_the_error_page_and_keeps_the_cart(self):
        self.api.list_countries.side_effect = ApiError(503, {"detail": "down"})

        for url in ("/shop/cart/", "/account/addresses/new/"):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 503)
                self.assertTemplateUsed(response, "storefront/api_error.html")
        self.assertEqual(self.cart(), {1: 1})

    def test_an_address_list_outage_shows_the_error_page_and_keeps_the_cart(self):
        self.api.list_addresses.side_effect = ApiError(503, {"detail": "down"})

        response = self.client.get("/shop/cart/")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.cart(), {1: 1})

    def test_the_cart_recovers_once_the_countries_come_back(self):
        self.api.list_countries.side_effect = ApiError(503, {"detail": "down"})
        self.client.get("/shop/cart/")
        self.api.list_countries.side_effect = None
        self.api.list_countries.return_value = [{"code": "PH", "name": "Philippines"}]

        response = self.client.get("/shop/cart/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Philippines")
