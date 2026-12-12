from django.conf import settings
from django.test import Client

from storefront.api import ApiError
from storefront.session import TOKEN_KEY, USER_KEY

from .helpers import CUSTOMER, STAFF, StorefrontTestCase

URL = "/account/"
NAMED = {**CUSTOMER, "full_name": "Alice Reyes"}
NO_NAME_LINE = "You haven't added your name yet."
THROTTLED = "Too many changes in a short time. Wait a minute, then save again."


class LoginRequiredTests(StorefrontTestCase):
    def test_anonymous_get_and_post_are_sent_to_login(self):
        for response in (self.client.get(URL), self.client.post(URL, {"full_name": "Alice Reyes"})):
            with self.subTest(method=response.wsgi_request.method):
                self.assertRedirects(response, "/account/login/?next=%2Faccount%2F", fetch_redirect_response=False)
        self.api.me.assert_not_called()
        self.api.update_me.assert_not_called()


class AccountPageTests(StorefrontTestCase):
    def setUp(self):
        super().setUp()
        self.log_in()

    def test_shows_the_account_read_only_and_the_name_prefilled(self):
        self.api.me.return_value = NAMED

        response = self.client.get(URL)

        self.assertContains(response, "<h1>Your account</h1>", html=True)
        self.assertContains(response, "<dt>Username</dt><dd>alice</dd>", html=True)
        self.assertContains(response, "<dt>Email</dt><dd>alice@example.com</dd>", html=True)
        self.assertContains(response, "You can't change your username or email here.")
        self.assertEqual(response.context["form"].initial, {"full_name": "Alice Reyes"})
        self.assertContains(response, 'value="Alice Reyes"')
        self.assertNotContains(response, NO_NAME_LINE)
        self.assertNotContains(response, "autofocus")

    def test_get_refreshes_the_session_user_from_the_api(self):
        self.api.me.return_value = NAMED

        self.client.get(URL)

        self.assertEqual(self.client.session[USER_KEY]["full_name"], "Alice Reyes")
        self.assertEqual(self.client.session[TOKEN_KEY], "secret-token")

    def test_get_with_an_unchanged_account_sends_no_session_cookie(self):
        # CR-2: resending the signed cookie could overwrite a cart change made in another tab.
        self.api.me.return_value = CUSTOMER

        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_get_with_a_changed_account_sends_the_session_cookie(self):
        self.api.me.return_value = NAMED

        response = self.client.get(URL)

        self.assertIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_no_name_yet_shows_the_line_and_an_empty_field(self):
        self.api.me.return_value = CUSTOMER

        response = self.client.get(URL)

        self.assertContains(response, NO_NAME_LINE)
        self.assertEqual(response.context["form"].initial, {"full_name": ""})

    def test_account_values_are_escaped(self):
        self.api.me.return_value = {**CUSTOMER, "username": "<b>al</b>", "full_name": '"><script>x</script>'}

        response = self.client.get(URL)

        self.assertNotContains(response, "<b>al</b>")
        self.assertNotContains(response, "<script>x</script>")
        self.assertContains(response, "&lt;b&gt;al&lt;/b&gt;")

    def test_get_401_signs_out_through_the_middleware(self):
        self.api.me.side_effect = ApiError(401, {"detail": "Invalid token."})

        response = self.client.get(URL)

        self.assertRedirects(response, "/account/login/?next=%2Faccount%2F", fetch_redirect_response=False)
        self.assertNotIn(TOKEN_KEY, self.client.session)
        self.assertNotIn(USER_KEY, self.client.session)


class SaveNameTests(StorefrontTestCase):
    def setUp(self):
        super().setUp()
        self.log_in()

    def test_valid_post_saves_refreshes_the_session_and_redirects(self):
        self.api.update_me.return_value = NAMED

        response = self.client.post(URL, {"full_name": "  Alice Reyes "})

        self.api.update_me.assert_called_once_with("Alice Reyes")
        self.assertRedirects(response, URL, fetch_redirect_response=False)
        self.assertEqual(self.messages(response), ["Your name is saved."])
        self.assertEqual(self.client.session[USER_KEY], NAMED)
        self.assertEqual(self.client.session[TOKEN_KEY], "secret-token")

    def test_blank_looking_name_makes_no_api_call(self):
        for value in ["\u3164", "\u2800", "\U00016fe4", "\ufe0f"]:
            with self.subTest(code=f"U+{ord(value):04X}"):
                response = self.client.post(URL, {"full_name": value})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"].errors["full_name"], ["Enter your name."])
        self.api.update_me.assert_not_called()

    def test_invalid_post_makes_no_api_call_and_focuses_the_field(self):
        cases = [("", "Enter your name."), ("   ", "Enter your name."),
                 ("a" * 101, "Keep your name to 100 characters or fewer.")]
        for value, message in cases:
            with self.subTest(value=value):
                response = self.client.post(URL, {"full_name": value})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"].errors["full_name"], [message])
                self.assertEqual(response.content.decode().count("autofocus"), 1)
                self.assertTrue(response.context["form"].fields["full_name"].widget.attrs["autofocus"])
                self.assertContains(response, NO_NAME_LINE)
        self.api.update_me.assert_not_called()
        self.api.me.assert_not_called()

    def test_api_400_lands_on_the_field_and_leaves_the_session(self):
        hidden = "Your name has a hidden character we can't accept. Try typing it instead of pasting it."
        self.api.update_me.side_effect = ApiError(400, {"full_name": [hidden]})

        response = self.client.post(URL, {"full_name": "Ana‮Reyes"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["full_name"], [hidden])
        self.assertTrue(response.context["form"].fields["full_name"].widget.attrs["autofocus"])
        self.assertEqual(self.client.session[USER_KEY], CUSTOMER)
        self.api.me.assert_not_called()

    def test_throttled_save_keeps_the_typed_name_and_explains(self):
        self.api.update_me.side_effect = ApiError(429, {"detail": "Request was throttled. Expected available in 42 seconds."})

        response = self.client.post(URL, {"full_name": "Ana Reyes"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].non_field_errors(), [THROTTLED])
        self.assertNotContains(response, "Request was throttled")
        self.assertContains(response, 'value="Ana Reyes"')
        self.assertTrue(response.context["form"].fields["full_name"].widget.attrs["autofocus"])
        self.assertEqual(self.client.session[USER_KEY], CUSTOMER)

    def test_post_401_signs_out_through_the_middleware(self):
        self.api.update_me.side_effect = ApiError(401, {"detail": "Invalid token."})

        response = self.client.post(URL, {"full_name": "Ana Reyes"})

        self.assertRedirects(response, "/account/login/?next=%2Faccount%2F", fetch_redirect_response=False)
        self.assertNotIn(TOKEN_KEY, self.client.session)
        self.assertNotIn(USER_KEY, self.client.session)
        self.assertIn("Your session has expired. Please log in again.", self.messages(response))

    def test_unavailable_api_shows_the_error_page(self):
        self.api.update_me.side_effect = ApiError(503, {"detail": "The shop service is unavailable."})

        response = self.client.post(URL, {"full_name": "Ana Reyes"})

        self.assertTemplateUsed(response, "storefront/api_error.html")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.session[USER_KEY], CUSTOMER)

    def test_post_without_a_csrf_token_is_refused(self):
        self.client = Client(enforce_csrf_checks=True)
        self.log_in()

        response = self.client.post(URL, {"full_name": "Ana Reyes"})

        self.assertEqual(response.status_code, 403)
        self.api.update_me.assert_not_called()

    def test_a_saved_name_prefills_the_recipient_of_a_first_address(self):
        self.api.update_me.return_value = NAMED
        self.client.post(URL, {"full_name": "Alice Reyes"})

        response = self.client.get("/account/addresses/new/")

        self.assertEqual(response.context["form"].initial["recipient_name"], "Alice Reyes")
        self.assertContains(response, 'value="Alice Reyes"')


class NavigationTests(StorefrontTestCase):
    LINK = 'href="/account/">Account</a>'

    def test_signed_in_shoppers_and_staff_see_account_addresses_and_log_out_in_the_menu(self):
        for user in (CUSTOMER, STAFF):
            with self.subTest(user=user["username"]):
                self.log_in(user)

                content = self.client.get("/shop/").content.decode()
                menu = content[content.index('id="account-menu"'):]

                self.assertLess(
                    menu.index(self.LINK),
                    menu.index('href="/account/addresses/">Addresses</a>'),
                )
                self.assertLess(menu.index('href="/account/addresses/">Addresses</a>'), menu.index("Log out"))

    def test_visitors_do_not(self):
        self.assertNotContains(self.client.get("/shop/"), self.LINK)
