"""Start-up behaviour of config.settings, read from environment variables.

Settings load once per process, so each case imports them in a fresh interpreter with its own environment.
"""
import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

CONFIGURED = {"DJANGO_SECRET_KEY": "a-real-secret-key-for-the-test", "SSO_CLIENT_SECRET": "a-real-shared-sso-secret"}
CONTROLLED = (
    "DJANGO_DEBUG",
    "DJANGO_SECRET_KEY",
    "SSO_CLIENT_SECRET",
    "DJANGO_SECURE_COOKIES",
    "DJANGO_NUM_PROXIES",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "PAYMONGO_SECRET_KEY",
    "PAYMONGO_WEBHOOK_SECRET",
    "PAYMONGO_ALLOW_TEST_MODE",
    "UNPAID_ORDER_HOURS",
)
# Set empty, these beat whatever key a developer keeps in shop-api/.env, so each case starts with payment off.
PAYMENT_OFF = {"PAYMONGO_SECRET_KEY": "", "PAYMONGO_WEBHOOK_SECRET": ""}
READ = (
    "import json, config.settings as s;"
    "print(json.dumps({'session': s.SESSION_COOKIE_NAME, 'csrf': s.CSRF_COOKIE_NAME,"
    " 'session_secure': s.SESSION_COOKIE_SECURE, 'csrf_secure': s.CSRF_COOKIE_SECURE,"
    " 'proxies': s.REST_FRAMEWORK['NUM_PROXIES']}))"
)
# Django's own defaults for the two cookie attributes the __Host- prefix forbids changing.
HOST_PREFIX_ATTRIBUTES = (
    "import django.conf.global_settings as g, config.settings as s;"
    "print(getattr(s, 'SESSION_COOKIE_DOMAIN', g.SESSION_COOKIE_DOMAIN),"
    " getattr(s, 'SESSION_COOKIE_PATH', g.SESSION_COOKIE_PATH),"
    " getattr(s, 'CSRF_COOKIE_DOMAIN', g.CSRF_COOKIE_DOMAIN),"
    " getattr(s, 'CSRF_COOKIE_PATH', g.CSRF_COOKIE_PATH))"
)


def run_python(code: str, **env: str) -> subprocess.CompletedProcess:
    environment = {name: value for name, value in os.environ.items() if name not in CONTROLLED}
    environment.update(PAYMENT_OFF)
    environment.update(env)
    return subprocess.run(
        [sys.executable, "-c", code], cwd=settings.BASE_DIR, env=environment, capture_output=True, text=True, timeout=60
    )


def load_settings(**env: str) -> subprocess.CompletedProcess:
    return run_python(READ, **env)


def loaded(**env: str) -> dict:
    result = load_settings(**env)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class SecureCookiesTests(SimpleTestCase):
    def test_off_by_default_keeps_plain_names_and_no_secure_flag(self):
        values = loaded()

        self.assertEqual(values["session"], "shopapi_sessionid")
        self.assertEqual(values["csrf"], "shopapi_csrftoken")
        self.assertFalse(values["session_secure"])
        self.assertFalse(values["csrf_secure"])

    def test_on_prefixes_both_cookies_and_marks_them_secure(self):
        values = loaded(DJANGO_DEBUG="0", DJANGO_SECURE_COOKIES="1", **CONFIGURED)

        self.assertEqual(values["session"], "__Host-shopapi_sessionid")
        self.assertEqual(values["csrf"], "__Host-shopapi_csrftoken")
        self.assertTrue(values["session_secure"])
        self.assertTrue(values["csrf_secure"])

    def test_on_leaves_the_domain_unset_and_the_path_at_root_as_the_host_prefix_requires(self):
        result = run_python(HOST_PREFIX_ATTRIBUTES, DJANGO_SECURE_COOKIES="1")

        self.assertEqual(result.stdout.split(), ["None", "/", "None", "/"], result.stderr)

    def test_only_the_value_1_turns_it_on(self):
        for value in ("0", "", "true", "yes"):
            with self.subTest(value):
                self.assertEqual(loaded(DJANGO_SECURE_COOKIES=value)["session"], "shopapi_sessionid")

    def test_the_old_secure_variables_alone_are_refused_at_start_up(self):
        for name in ("SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE"):
            with self.subTest(name):
                result = load_settings(**{name: "1"})

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(f"{name} is no longer read. Set DJANGO_SECURE_COOKIES instead", result.stderr)

    def test_the_old_variables_are_tolerated_when_the_new_switch_is_set(self):
        values = loaded(SESSION_COOKIE_SECURE="1", DJANGO_SECURE_COOKIES="0")

        self.assertFalse(values["session_secure"])


class StaticStorageTests(SimpleTestCase):
    STORAGES = "import json, config.settings as s; print(json.dumps(s.STORAGES))"
    MANIFEST = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    PLAIN = "django.contrib.staticfiles.storage.StaticFilesStorage"
    FILE_SYSTEM = "django.core.files.storage.FileSystemStorage"

    def storages(self, **env: str) -> dict:
        result = run_python(self.STORAGES, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_debug_on_serves_static_files_under_their_own_names(self):
        self.assertEqual(self.storages(DJANGO_DEBUG="1")["staticfiles"]["BACKEND"], self.PLAIN)

    def test_debug_is_on_by_default(self):
        self.assertEqual(self.storages()["staticfiles"]["BACKEND"], self.PLAIN)

    def test_debug_off_hashes_static_file_names(self):
        self.assertEqual(self.storages(DJANGO_DEBUG="0", **CONFIGURED)["staticfiles"]["BACKEND"], self.MANIFEST)

    def test_uploads_go_to_the_file_system_whatever_debug_is(self):
        for env in ({"DJANGO_DEBUG": "1"}, {"DJANGO_DEBUG": "0", **CONFIGURED}):
            with self.subTest(env["DJANGO_DEBUG"]):
                self.assertEqual(self.storages(**env)["default"]["BACKEND"], self.FILE_SYSTEM)


class NumProxiesTests(SimpleTestCase):
    def test_defaults_to_no_trusted_proxy_so_forwarded_for_is_ignored(self):
        self.assertEqual(loaded()["proxies"], 0)

    def test_comes_from_the_environment(self):
        self.assertEqual(loaded(DJANGO_NUM_PROXIES="2")["proxies"], 2)

    def test_a_non_number_is_refused_at_start_up(self):
        self.assertNotEqual(load_settings(DJANGO_NUM_PROXIES="many").returncode, 0)


class ProductionSecretsTests(SimpleTestCase):
    def test_debug_off_refuses_the_committed_dev_defaults(self):
        for label, env in {
            "no secret key": {"SSO_CLIENT_SECRET": CONFIGURED["SSO_CLIENT_SECRET"]},
            "no sso secret": {"DJANGO_SECRET_KEY": CONFIGURED["DJANGO_SECRET_KEY"]},
            "empty secret key": {**CONFIGURED, "DJANGO_SECRET_KEY": ""},
            "empty sso secret": {**CONFIGURED, "SSO_CLIENT_SECRET": ""},
        }.items():
            with self.subTest(label):
                result = load_settings(DJANGO_DEBUG="0", **env)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("must be set to a non-default value when DJANGO_DEBUG is off", result.stderr)

    def test_the_error_names_the_variable_that_is_missing(self):
        self.assertIn("DJANGO_SECRET_KEY", load_settings(DJANGO_DEBUG="0").stderr)
        only_key = load_settings(DJANGO_DEBUG="0", DJANGO_SECRET_KEY=CONFIGURED["DJANGO_SECRET_KEY"])
        self.assertIn("SSO_CLIENT_SECRET must be set", only_key.stderr)

    def test_debug_off_with_real_secrets_starts(self):
        self.assertEqual(load_settings(DJANGO_DEBUG="0", **CONFIGURED).returncode, 0)

    def test_debug_on_accepts_the_dev_defaults(self):
        self.assertEqual(load_settings(DJANGO_DEBUG="1").returncode, 0)


class PayMongoStartUpTests(SimpleTestCase):
    TEST_KEY = {"PAYMONGO_SECRET_KEY": "sk_test_abc123"}
    LIVE_KEY = {"PAYMONGO_SECRET_KEY": "sk_live_abc123"}

    def test_a_test_key_is_refused_when_debug_is_off(self):
        result = load_settings(DJANGO_DEBUG="0", **CONFIGURED, **self.TEST_KEY)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PAYMONGO_SECRET_KEY must be a live key", result.stderr)

    def test_a_test_key_starts_when_test_mode_is_allowed(self):
        result = load_settings(DJANGO_DEBUG="0", PAYMONGO_ALLOW_TEST_MODE="1", **CONFIGURED, **self.TEST_KEY)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_only_the_value_1_allows_test_mode(self):
        for value in ("0", "", "true"):
            with self.subTest(value):
                result = load_settings(DJANGO_DEBUG="0", PAYMONGO_ALLOW_TEST_MODE=value, **CONFIGURED, **self.TEST_KEY)

                self.assertNotEqual(result.returncode, 0)

    def test_a_live_key_starts_when_debug_is_off(self):
        self.assertEqual(load_settings(DJANGO_DEBUG="0", **CONFIGURED, **self.LIVE_KEY).returncode, 0)

    def test_no_key_starts_when_debug_is_off(self):
        self.assertEqual(load_settings(DJANGO_DEBUG="0", **CONFIGURED).returncode, 0)

    def test_a_test_key_starts_when_debug_is_on(self):
        self.assertEqual(load_settings(DJANGO_DEBUG="1", **self.TEST_KEY).returncode, 0)

    def test_a_name_missing_from_the_environment_falls_back_to_the_env_file_then_the_default(self):
        # The loader is pointed at a temporary file, so the developer's own shop-api/.env is never read.
        result = run_python(
            "import tempfile, pathlib, config.settings as s; from config.env_file import read_env_file;"
            "f = pathlib.Path(tempfile.mkdtemp()) / '.env'; f.write_text('X_NAME=from-file\\n');"
            "s._env_file = read_env_file(f);"
            "print(s._env_or_file('X_NAME', 'dflt'), s._env_or_file('Y_NAME', 'dflt'))"
        )

        self.assertEqual(result.stdout.split(), ["from-file", "dflt"], result.stderr)

    def test_the_environment_wins_over_the_env_file_even_when_empty(self):
        result = run_python(
            "import config.settings as s; s._env_file = {'K': 'from-file'};"
            "import os; os.environ['K'] = '';"
            "print(repr(s._env_or_file('K', 'dflt')))"
        )

        self.assertEqual(result.stdout.strip(), "''", result.stderr)


class UnpaidOrderHoursTests(SimpleTestCase):
    HOURS = "import config.settings as s; print(s.UNPAID_ORDER_HOURS)"

    def test_defaults_to_24(self):
        self.assertEqual(run_python(self.HOURS).stdout.strip(), "24")

    def test_empty_falls_back_to_24(self):
        self.assertEqual(run_python(self.HOURS, UNPAID_ORDER_HOURS="").stdout.strip(), "24")

    def test_comes_from_the_environment(self):
        self.assertEqual(run_python(self.HOURS, UNPAID_ORDER_HOURS="6").stdout.strip(), "6")

    def test_less_than_one_is_refused_at_start_up(self):
        for value in ("0", "-3"):
            with self.subTest(value):
                result = run_python(self.HOURS, UNPAID_ORDER_HOURS=value)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("UNPAID_ORDER_HOURS must be at least 1", result.stderr)
