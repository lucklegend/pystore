"""The sso redeem throttle keys on the client address, so X-Forwarded-For counts only as far as proxies are trusted."""
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle

REDEEM = "/api/auth/handoff/redeem/"
SECRET = "the-shared-secret"


def with_proxies(count: int) -> dict:
    return {**settings.REST_FRAMEWORK, "NUM_PROXIES": count}


@override_settings(SSO_CLIENT_SECRET=SECRET)
class ForwardedForTests(APITestCase):
    def setUp(self):
        cache.clear()
        allowed, _ = ScopedRateThrottle().parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["sso"])
        self.allowed = allowed

    def guess(self, forwarded_for: str, remote_addr: str = "192.0.2.10"):
        return self.client.post(
            REDEEM,
            {"code": "x", "state": "y"},
            format="json",
            HTTP_X_SSO_CLIENT_SECRET="wrong",
            HTTP_X_FORWARDED_FOR=forwarded_for,
            REMOTE_ADDR=remote_addr,
        )

    def test_with_no_trusted_proxy_the_forwarded_header_is_ignored(self):
        with override_settings(REST_FRAMEWORK=with_proxies(0)):
            for n in range(self.allowed):
                self.guess(f"198.51.100.{n}")

            self.assertEqual(self.guess("203.0.113.9").status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_with_one_trusted_proxy_a_client_cannot_vary_what_it_prepends(self):
        # The trusted proxy appends the real peer, so only the last entry is believed.
        with override_settings(REST_FRAMEWORK=with_proxies(1)):
            for n in range(self.allowed):
                self.guess(f"198.51.100.{n}, 203.0.113.50")

            self.assertEqual(self.guess("198.51.100.250, 203.0.113.50").status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_with_one_trusted_proxy_other_real_clients_are_not_locked_out(self):
        with override_settings(REST_FRAMEWORK=with_proxies(1)):
            for _ in range(self.allowed):
                self.guess("203.0.113.50")

            self.assertEqual(self.guess("203.0.113.51").status_code, status.HTTP_403_FORBIDDEN)
