"""The signed-cookie session end to end: what the cookie holds, what a forged one gets, what logout leaves."""
from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.test import override_settings

from config.fixture_secrets import USER_PASSWORD
from storefront.api import ApiError
from storefront.cart import CART_KEY
from storefront.session import TOKEN_KEY, USER_KEY

from .helpers import CUSTOMER, STAFF, StorefrontTestCase

LOGIN = "/account/login/"
LOGOUT = "/account/logout/"
SSO_LOGOUT = "/account/sso/logout/"


def cookie(client) -> str:
    return client.cookies[settings.SESSION_COOKIE_NAME].value


def tamper(value: str) -> str:
    """The same cookie with its last signature character changed."""
    return value[:-1] + ("A" if value[-1] != "A" else "B")


class CookieContentsTests(StorefrontTestCase):
    def sign_in_through_the_form(self):
        self.api.login.return_value = {"token": "tok", "user": CUSTOMER}
        return self.client.post(LOGIN, {"username": "alice", "password": USER_PASSWORD})

    def test_the_cookie_is_http_only_same_site_lax_and_expires_with_the_configured_age(self):
        morsel = self.sign_in_through_the_form().cookies[settings.SESSION_COOKIE_NAME]

        self.assertTrue(morsel["httponly"])
        self.assertEqual(morsel["samesite"], "Lax")
        self.assertEqual(int(morsel["max-age"]), settings.SESSION_COOKIE_AGE)
        self.assertEqual(morsel["path"], "/")

    def test_the_cookie_carries_the_token_and_the_user_record_and_nothing_secret_besides(self):
        self.sign_in_through_the_form()

        contents = SessionStore(cookie(self.client)).load()

        self.assertEqual(contents[TOKEN_KEY], "tok")
        self.assertEqual(contents[USER_KEY], CUSTOMER)
        self.assertEqual({key for key in contents if not key.startswith("_")}, {TOKEN_KEY, USER_KEY})
        self.assertNotIn(USER_PASSWORD, cookie(self.client))

    def test_the_cookie_is_signed_so_a_changed_value_gives_an_empty_session(self):
        self.log_in()

        self.assertEqual(SessionStore(cookie(self.client)).load()[TOKEN_KEY], "secret-token")
        self.assertEqual(SessionStore(tamper(cookie(self.client))).load(), {})


class ForgedCookieTests(StorefrontTestCase):
    def test_a_genuine_cookie_is_a_signed_in_visitor(self):
        self.log_in()

        self.assertRedirects(self.client.get(LOGIN), "/shop/", fetch_redirect_response=False)

    def test_a_cookie_with_a_changed_signature_is_an_anonymous_visitor(self):
        self.log_in()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = tamper(cookie(self.client))

        response = self.client.get("/shop/orders/")

        self.assertRedirects(response, f"{LOGIN}?next=/shop/orders/", fetch_redirect_response=False)
        self.api.list_orders.assert_not_called()

    def test_a_cookie_whose_payload_was_swapped_for_staff_keeps_the_old_signature_and_is_refused(self):
        self.log_in(CUSTOMER)
        customer_cookie = cookie(self.client)
        self.log_in(STAFF)
        staff_payload, _, _ = cookie(self.client).rpartition(":")
        _, _, customer_signature = customer_cookie.rpartition(":")
        self.client.cookies[settings.SESSION_COOKIE_NAME] = f"{staff_payload}:{customer_signature}"

        response = self.client.get("/shop/manage/products/")

        self.assertRedirects(response, f"{LOGIN}?next=/shop/manage/products/", fetch_redirect_response=False)

    def test_a_cookie_signed_with_another_secret_key_is_refused(self):
        with override_settings(SECRET_KEY="some-other-deployments-secret-key"):
            self.log_in()
        self.assertTrue(cookie(self.client))

        response = self.client.get("/shop/orders/")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(LOGIN))

    def test_garbage_in_the_cookie_does_not_break_the_page(self):
        self.client.cookies[settings.SESSION_COOKIE_NAME] = "not-a-signed-value"

        self.assertEqual(self.client.get(LOGIN).status_code, 200)


class LogoutEmptiesTheCartTests(StorefrontTestCase):
    def test_logout_leaves_the_next_visitor_an_empty_cart(self):
        self.log_in()
        self.fill_cart({3: 2, 4: 1})
        self.assertEqual(self.cart(), {3: 2, 4: 1})

        self.client.post(LOGOUT)

        self.assertEqual(self.cart(), {})
        self.assertNotIn(CART_KEY, self.client.session)

    def test_logout_empties_the_cart_even_when_shop_api_is_down(self):
        self.log_in()
        self.fill_cart({3: 2})
        self.api.logout.side_effect = ApiError(503, None)

        self.client.post(LOGOUT)

        self.assertEqual(self.cart(), {})

    def test_a_logout_from_the_cms_that_finds_the_token_dead_also_empties_the_cart(self):
        self.log_in(STAFF)
        self.fill_cart({3: 2})
        self.api.me.side_effect = ApiError(401, {"detail": "Invalid token."})

        self.client.get(SSO_LOGOUT)

        self.assertNotIn(TOKEN_KEY, self.client.session)
        self.assertEqual(self.cart(), {})

    def test_a_cms_logout_link_while_the_token_is_alive_leaves_the_cart_alone(self):
        self.log_in(STAFF)
        self.fill_cart({3: 2})
        self.api.me.return_value = STAFF

        self.client.get(SSO_LOGOUT)

        self.assertEqual(self.cart(), {3: 2})
