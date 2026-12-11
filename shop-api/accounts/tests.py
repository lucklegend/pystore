import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import Client, override_settings
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle
from wagtail.admin.utils import get_user_display_name

from accounts.models import HandoffCode
from accounts.names import BLANK_MESSAGE, HIDDEN_CHARACTER_MESSAGE, TOO_LONG_MESSAGE
from accounts.serializers import PASSWORD_TOO_SIMILAR_MESSAGE
from accounts.services import mint_code, redeem_code
from accounts.views import INVALID_HANDOFF
from config.fixture_secrets import USER_PASSWORD, WRONG_PASSWORD
from store.tests.factories import make_user

User = get_user_model()

REGISTER = "/api/auth/register/"
LOGIN = "/api/auth/login/"
LOGOUT = "/api/auth/logout/"
ME = "/api/auth/me/"
HANDOFF = "/api/auth/handoff/"
REDEEM = "/api/auth/handoff/redeem/"

CMS = HandoffCode.Audience.CMS
STOREFRONT = HandoffCode.Audience.STOREFRONT
STATE = secrets.token_urlsafe(32)
CLIENT_SECRET = secrets.token_urlsafe(32)


class RegisterTests(APITestCase):
    def register(self, **overrides):
        payload = {
            "username": "alice",
            "email": "alice@example.com",
            "password": USER_PASSWORD,
            "full_name": "Alice Reyes",
            **overrides,
        }
        # An override of None leaves the key out.
        payload = {key: value for key, value in payload.items() if value is not None}
        return self.client.post(REGISTER, payload, format="json")

    def test_creates_user_and_returns_token(self):
        response = self.register()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(username="alice")
        self.assertTrue(user.check_password(USER_PASSWORD))
        self.assertFalse(user.is_staff)
        self.assertEqual(response.data["token"], Token.objects.get(user=user).key)
        self.assertEqual(
            response.data["user"],
            {
                "id": user.pk,
                "username": "alice",
                "email": "alice@example.com",
                "full_name": "Alice Reyes",
                "is_staff": False,
            },
        )
        self.assertNotIn("password", response.data["user"])

    def test_cannot_register_as_staff(self):
        self.register(is_staff=True)

        self.assertFalse(User.objects.get(username="alice").is_staff)

    def test_stores_the_cleaned_name_split_at_the_first_space(self):
        response = self.register(full_name="  Alice \t Reyes\nMaria ")

        user = User.objects.get(username="alice")
        self.assertEqual((user.first_name, user.last_name), ("Alice", "Reyes Maria"))
        self.assertEqual(response.data["user"]["full_name"], "Alice Reyes Maria")

    def test_ignores_first_and_last_name_in_the_payload(self):
        self.register(first_name="Mallory", last_name="Admin")

        user = User.objects.get(username="alice")
        self.assertEqual((user.first_name, user.last_name), ("Alice", "Reyes"))

    def test_rejects_a_missing_or_unusable_name(self):
        cases = {
            "missing": (None, BLANK_MESSAGE),
            "blank": ("", BLANK_MESSAGE),
            "whitespace only": (" \t\n ", BLANK_MESSAGE),
            "hangul filler only": ("\u3164", BLANK_MESSAGE),
            "too long": ("a" * 101, TOO_LONG_MESSAGE),
            "control character": ("Alice\x1bReyes", HIDDEN_CHARACTER_MESSAGE),
            "bidi override": ("Alice \u202eseyeR", HIDDEN_CHARACTER_MESSAGE),
        }
        for label, (full_name, message) in cases.items():
            with self.subTest(label):
                response = self.register(full_name=full_name)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["full_name"], [message])
        self.assertFalse(User.objects.exists())

    def test_rejects_every_kind_of_blank_looking_name_and_creates_nothing(self):
        # One from each group of the blank set: Hangul filler, braille blank, hieroglyph blank, Khitan filler,
        # variation selector, and the grapheme joiner.
        for full_name in ["\u2800", "\U00013441", "\U00016fe4", "\ufe0f", "\u034f", "\u115f\u1160", " \u3164 \u2800 "]:
            with self.subTest(code=[f"U+{ord(char):04X}" for char in full_name]):
                response = self.register(full_name=full_name)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data["full_name"], [BLANK_MESSAGE])
        self.assertFalse(User.objects.exists())

    def test_keeps_a_blank_looking_letter_inside_a_visible_name(self):
        response = self.register(full_name="Alice\u3164Reyes")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["user"]["full_name"], "Alice\u3164Reyes")
        self.assertEqual(User.objects.get(username="alice").first_name, "Alice\u3164Reyes")

    def test_rejects_a_password_like_the_name(self):
        full_name = "Alice Reyes Maria"

        response = self.register(full_name=full_name, password=full_name.replace(" ", ""))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["password"], [PASSWORD_TOO_SIMILAR_MESSAGE])
        self.assertFalse(User.objects.exists())

    def test_rejects_duplicate_email_case_insensitively(self):
        User.objects.create_user(username="existing", email="Alice@Example.com", password=USER_PASSWORD)

        response = self.register()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["email"], ["An account with this email already exists."])

    def test_requires_email(self):
        for email in ("", None):
            with self.subTest(email=email):
                payload = {"username": "alice", "password": USER_PASSWORD}
                if email is not None:
                    payload["email"] = email

                response = self.client.post(REGISTER, payload, format="json")

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("email", response.data)

    def test_rejects_weak_passwords(self):
        cases = {
            "too short": secrets.token_hex(2),
            "too common": "password",
            "all digits": str(secrets.randbelow(9 * 10**9) + 10**9),
            "like username": f"alice{secrets.randbelow(900) + 100}",
        }
        for label, password in cases.items():
            with self.subTest(label):
                response = self.register(password=password)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertTrue(response.data["password"])
        self.assertFalse(User.objects.exists())


class LoginTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", email="a@example.com", password=USER_PASSWORD)

    def test_returns_token_and_user(self):
        response = self.client.post(LOGIN, {"username": "alice", "password": USER_PASSWORD}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["token"], Token.objects.get(user=self.user).key)
        self.assertEqual(response.data["user"]["username"], "alice")

    def test_reuses_an_existing_token(self):
        token = Token.objects.create(user=self.user)

        response = self.client.post(LOGIN, {"username": "alice", "password": USER_PASSWORD}, format="json")

        self.assertEqual(response.data["token"], token.key)

    def test_wrong_password_is_400(self):
        response = self.client.post(LOGIN, {"username": "alice", "password": WRONG_PASSWORD}, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Token.objects.exists())


class LogoutTests(APITestCase):
    def test_deletes_the_token(self):
        user = User.objects.create_user(username="alice", password=USER_PASSWORD)
        token = Token.objects.create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

        response = self.client.post(LOGOUT)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Token.objects.exists())
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_requires_authentication(self):
        self.assertEqual(self.client.post(LOGOUT).status_code, status.HTTP_401_UNAUTHORIZED)


class LogoutEverywhereTests(APITestCase):
    def test_also_ends_the_users_shop_api_sessions(self):
        user = make_user(is_staff=True)
        other = make_user()
        token = Token.objects.create(user=user)
        cms_browser, other_browser = Client(), Client()
        cms_browser.force_login(user)  # recorded as a LoginSession by the user_logged_in signal
        other_browser.force_login(other)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

        response = self.client.post(LOGOUT)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Session.objects.filter(session_key=cms_browser.session.session_key).exists())
        self.assertTrue(Session.objects.filter(session_key=other_browser.session.session_key).exists())


class HandoffTests(APITestCase):
    def mint(self, user, state=STATE):
        token, _ = Token.objects.get_or_create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        return self.client.post(HANDOFF, {"state": state}, format="json")

    @override_settings(SSO_CODE_TTL_SECONDS=45)
    def test_staff_and_superusers_get_a_cms_code_for_their_state(self):
        staff = make_user(is_staff=True)
        superuser = User.objects.create_user(username="root", password=USER_PASSWORD, is_superuser=True)
        for user in (staff, superuser):
            with self.subTest(user.username):
                response = self.mint(user)

                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.assertEqual(response.data["expires_in"], 45)
                self.assertEqual(redeem_code(response.data["code"], CMS, STATE), user)

    def test_customer_is_forbidden(self):
        response = self.mint(make_user())

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(HandoffCode.objects.exists())

    def test_requires_a_token(self):
        response = self.client.post(HANDOFF, {"state": STATE}, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_state_is_required_and_capped(self):
        staff = make_user(is_staff=True)
        for label, state in {"blank": "", "too long": "s" * 129}.items():
            with self.subTest(label):
                response = self.mint(staff, state)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("state", response.data)
        self.assertFalse(HandoffCode.objects.exists())


@override_settings(SSO_CLIENT_SECRET=CLIENT_SECRET)
class HandoffRedeemTests(APITestCase):
    def setUp(self):
        cache.clear()  # the throttle's history lives in the cache and would carry over between tests
        self.staff = make_user(is_staff=True)
        self.code = mint_code(self.staff, STOREFRONT, STATE)

    def redeem(self, *, code=None, state=STATE, secret=CLIENT_SECRET, **headers):
        if secret is not None:
            headers["HTTP_X_SSO_CLIENT_SECRET"] = secret
        return self.client.post(REDEEM, {"code": code or self.code, "state": state}, format="json", **headers)

    def test_returns_the_login_shape_for_the_codes_user(self):
        response = self.redeem()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["token"], Token.objects.get(user=self.staff).key)
        self.assertEqual(response.data["user"]["username"], self.staff.username)

    def test_ignores_a_token_sent_with_the_request(self):
        customer = make_user()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=customer).key}")

        response = self.redeem()

        self.assertEqual(response.data["user"]["username"], self.staff.username)

    def test_bad_secret_is_forbidden_and_leaves_the_code_unspent(self):
        for label, secret in {"missing": None, "wrong": "not-the-secret", "non-ascii": "sécret"}.items():
            with self.subTest(label):
                response = self.redeem(secret=secret)

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertNotIn("token", response.data)
        self.assertEqual(self.redeem().status_code, status.HTTP_200_OK)

    @override_settings(SSO_CLIENT_SECRET="")
    def test_an_unset_secret_lets_nobody_in(self):
        self.assertEqual(self.redeem(secret="").status_code, status.HTTP_403_FORBIDDEN)

    def test_replay_is_rejected(self):
        self.redeem()

        response = self.redeem()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {"detail": INVALID_HANDOFF})

    def test_wrong_state_is_rejected_and_spends_the_code(self):
        response = self.redeem(state="someone-elses-state")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {"detail": INVALID_HANDOFF})
        self.assertEqual(self.redeem().data, {"detail": INVALID_HANDOFF})

    def test_cms_code_is_rejected(self):
        code = mint_code(self.staff, CMS, STATE)

        self.assertEqual(self.redeem(code=code).data, {"detail": INVALID_HANDOFF})

    def test_oversized_state_is_rejected_before_redeeming(self):
        response = self.redeem(state="s" * 129)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("state", response.data)
        self.assertIsNone(HandoffCode.objects.get().used_at)

    def allowed_per_window(self) -> int:
        allowed, _ = ScopedRateThrottle().parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["sso"])
        return allowed

    def test_callers_without_the_secret_are_throttled(self):
        for _ in range(self.allowed_per_window()):
            self.redeem(secret="not-the-secret")

        self.assertEqual(self.redeem(secret="not-the-secret").status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_spoofed_forwarded_for_does_not_reset_the_throttle(self):
        for n in range(self.allowed_per_window()):
            self.redeem(secret="not-the-secret", HTTP_X_FORWARDED_FOR=f"198.51.100.{n}")

        response = self.redeem(secret="not-the-secret", HTTP_X_FORWARDED_FOR="203.0.113.1")

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_the_storefront_is_not_throttled_however_many_users_sign_in(self):
        for _ in range(self.allowed_per_window()):
            self.assertEqual(self.redeem(code="no-such-code").status_code, status.HTTP_400_BAD_REQUEST)

        self.assertEqual(self.redeem().status_code, status.HTTP_200_OK)

    def test_guessers_sharing_the_storefront_address_cannot_lock_it_out(self):
        for _ in range(self.allowed_per_window()):
            self.redeem(secret="not-the-secret")

        self.assertEqual(self.redeem().status_code, status.HTTP_200_OK)


class MeTests(APITestCase):
    def test_returns_the_current_user(self):
        user = User.objects.create_user(username="alice", email="a@example.com", is_staff=True)
        self.client.force_authenticate(user)

        response = self.client.get(ME)

        self.assertEqual(
            response.data,
            {"id": user.pk, "username": "alice", "email": "a@example.com", "full_name": "", "is_staff": True},
        )

    def test_includes_the_full_name_when_one_is_set(self):
        user = User.objects.create_user(username="alice", first_name="Alice", last_name="Reyes")
        self.client.force_authenticate(user)

        response = self.client.get(ME)

        self.assertEqual(response.data["full_name"], "Alice Reyes")

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)


class MeUpdateTests(APITestCase):
    def setUp(self):
        cache.clear()  # the write throttle's history lives in the cache and would carry over between tests
        self.user = make_user("alice")
        self.client.force_authenticate(self.user)

    def patch(self, payload):
        return self.client.patch(ME, payload, format="json")

    def name_columns(self, user=None):
        user = user or self.user
        user.refresh_from_db()
        return user.first_name, user.last_name

    def test_sets_the_name_and_returns_the_user(self):
        neighbour = make_user()

        response = self.patch({"full_name": "  Alice   Reyes "})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data,
            {
                "id": self.user.pk,
                "username": "alice",
                "email": "alice@example.com",
                "full_name": "Alice Reyes",
                "is_staff": False,
            },
        )
        self.assertEqual(self.name_columns(), ("Alice", "Reyes"))
        self.assertEqual(self.name_columns(neighbour), ("", ""))
        self.assertEqual(self.client.get(ME).data["full_name"], "Alice Reyes")

    def test_works_with_the_token_shop_web_sends(self):
        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.user).key}")

        response = self.patch({"full_name": "Alice Reyes"})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.name_columns(), ("Alice", "Reyes"))

    def test_rejects_a_missing_blank_or_invalid_name_and_keeps_the_old_one(self):
        User.objects.filter(pk=self.user.pk).update(first_name="Alice", last_name="Reyes")
        cases = {
            "missing": ({}, BLANK_MESSAGE),
            "blank": ({"full_name": ""}, BLANK_MESSAGE),
            "whitespace only": ({"full_name": "   "}, BLANK_MESSAGE),
            "hangul filler only": ({"full_name": "\u3164"}, BLANK_MESSAGE),
            "too long": ({"full_name": "a" * 101}, TOO_LONG_MESSAGE),
            "bidi isolate": ({"full_name": "Alice \u2067Reyes"}, HIDDEN_CHARACTER_MESSAGE),
        }
        for label, (payload, message) in cases.items():
            with self.subTest(label):
                response = self.patch(payload)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data, {"full_name": [message]})
                self.assertEqual(self.name_columns(), ("Alice", "Reyes"))

    def test_rejects_every_kind_of_blank_looking_name_and_keeps_the_old_one(self):
        User.objects.filter(pk=self.user.pk).update(first_name="Alice", last_name="Reyes")
        for full_name in ["\u2800", "\U00013442", "\U00016fe4", "\ufe0f", "\u034f", "\u115f\u1160", " \u3164 \u2800 "]:
            with self.subTest(code=[f"U+{ord(char):04X}" for char in full_name]):
                response = self.patch({"full_name": full_name})

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data, {"full_name": [BLANK_MESSAGE]})
                self.assertEqual(self.name_columns(), ("Alice", "Reyes"))

    def test_a_user_with_a_blank_looking_stored_name_can_set_a_real_one(self):
        User.objects.filter(pk=self.user.pk).update(first_name="\u3164", last_name="")

        response = self.patch({"full_name": "Alice Reyes"})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.name_columns(), ("Alice", "Reyes"))

    def test_keeps_a_blank_looking_letter_inside_a_visible_name(self):
        response = self.patch({"full_name": "Alice\u3164 Reyes"})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.name_columns(), ("Alice\u3164", "Reyes"))

    def test_ignores_every_other_field(self):
        response = self.patch(
            {
                "full_name": "Alice Reyes",
                "is_staff": True,
                "is_superuser": True,
                "username": "mallory",
                "email": "mallory@example.com",
                "first_name": "Mallory",
                "last_name": "Admin",
                "password": WRONG_PASSWORD,
            }
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(
            (self.user.username, self.user.email, self.user.first_name, self.user.last_name),
            ("alice", "alice@example.com", "Alice", "Reyes"),
        )
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)
        self.assertTrue(self.user.check_password(USER_PASSWORD))

    def test_requires_authentication(self):
        self.client.force_authenticate(None)

        response = self.patch({"full_name": "Alice Reyes"})

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.name_columns(), ("", ""))

    def test_put_is_not_allowed(self):
        response = self.client.put(ME, {"full_name": "Alice Reyes"}, format="json")

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.name_columns(), ("", ""))

    def allowed_per_window(self) -> int:
        allowed, _ = ScopedRateThrottle().parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["account"])
        return allowed

    def test_writes_are_throttled_per_user_and_reads_are_not(self):
        for _ in range(self.allowed_per_window()):
            self.patch({"full_name": "Alice Reyes"})

        throttled = self.patch({"full_name": "Alice Cruz"})
        reading = self.client.get(ME)
        someone_else = make_user()
        self.client.force_authenticate(someone_else)
        their_write = self.patch({"full_name": "Bea Santos"})

        self.assertEqual(throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(self.name_columns(), ("Alice", "Reyes"))
        self.assertEqual(reading.status_code, status.HTTP_200_OK)
        self.assertEqual(their_write.status_code, status.HTTP_200_OK)

    def test_the_cms_shows_the_name_set_here(self):
        self.patch({"full_name": "Alice Reyes Maria"})

        self.user.refresh_from_db()
        self.assertEqual(get_user_display_name(self.user), "Alice Reyes Maria")
