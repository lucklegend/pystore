"""Settings for the shop REST API.

Values that differ between environments come from environment variables;
the defaults are for local development only.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.env_file import read_env_file
from store.hitpay import LIVE_API_URL, is_live_url, is_sendable_key
from store.paymongo import is_live_key

BASE_DIR = Path(__file__).resolve().parent.parent

DEV_SECRET_KEY = "dev-only-insecure-api-key-change-me"
DEV_SSO_CLIENT_SECRET = "dev-only-insecure-sso-secret-change-me"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", DEV_SECRET_KEY)
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
# Masks HITPAY_SALT on the debug error page and in error reports, which Django's own filter would show.
DEFAULT_EXCEPTION_REPORTER_FILTER = "config.error_reports.ShopExceptionReporterFilter"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

# The storefront (shop-web) and this project's own public address, for links and SSO redirects.
STOREFRONT_URL = os.environ.get("STOREFRONT_URL", "http://127.0.0.1:8080").rstrip("/")
SHOP_API_PUBLIC_URL = os.environ.get("SHOP_API_PUBLIC_URL", "http://127.0.0.1:8001").rstrip("/")
# Must equal shop-web's SSO_CLIENT_SECRET. The default is for development only.
SSO_CLIENT_SECRET = os.environ.get("SSO_CLIENT_SECRET", DEV_SSO_CLIENT_SECRET)
SSO_CODE_TTL_SECONDS = int(os.environ.get("SSO_CODE_TTL_SECONDS", "60"))

# PayMongo keys: from the environment, else the git-ignored .env. There is no committed default:
# with no secret key, payment is off. An sk_test_ key is test mode and an sk_live_ key is live.
_env_file = read_env_file(BASE_DIR / ".env")


def _env_or_file(name: str, default: str) -> str:
    """A variable set in the environment wins over .env, even when set empty: PAYMONGO_SECRET_KEY= turns payment off."""
    if name in os.environ:
        return os.environ[name]
    return _env_file.get(name, default)


PAYMONGO_SECRET_KEY = _env_or_file("PAYMONGO_SECRET_KEY", "")
PAYMONGO_WEBHOOK_SECRET = _env_or_file("PAYMONGO_WEBHOOK_SECRET", "")
PAYMONGO_API_URL = os.environ.get("PAYMONGO_API_URL", "https://api.paymongo.com/v1").rstrip("/")
# Every call to this URL carries the secret key, so it is never sent over plain HTTP.
if not PAYMONGO_API_URL.startswith("https://"):
    raise ImproperlyConfigured("PAYMONGO_API_URL must start with https://.")
# With DJANGO_DEBUG off a test key is refused unless this is 1, since anyone could then "pay" with
# PayMongo's published test cards. Switching to a live key needs no other change.
PAYMONGO_ALLOW_TEST_MODE = os.environ.get("PAYMONGO_ALLOW_TEST_MODE", "0") == "1"
# HitPay's keys, which turn on paying in SGD. With no API key, SGD is off and every new order is in PHP.
HITPAY_API_KEY = _env_or_file("HITPAY_API_KEY", "")
# The webhook endpoint's own salt, not the one shown beside the API key.
HITPAY_SALT = _env_or_file("HITPAY_SALT", "").strip()
# Live or sandbox: a HitPay key doesn't say which it is, so the address does. Also read from .env, so the server and
# the scheduled job agree.
HITPAY_API_URL = (_env_or_file("HITPAY_API_URL", "") or LIVE_API_URL).rstrip("/")
# Every call to this URL carries the API key, so only HitPay's own two addresses are accepted.
try:
    _hitpay_is_live = is_live_url(HITPAY_API_URL)
except ValueError as _error:
    raise ImproperlyConfigured(f"HITPAY_API_URL {_error}.") from None
if HITPAY_API_KEY and not is_sendable_key(HITPAY_API_KEY):
    raise ImproperlyConfigured("HITPAY_API_KEY holds a space or a character that isn't plain ASCII. Copy it again.")
if HITPAY_API_KEY and not HITPAY_SALT:
    raise ImproperlyConfigured("HITPAY_SALT must be set when HITPAY_API_KEY is.")
# As PAYMONGO_ALLOW_TEST_MODE, for HitPay's sandbox.
HITPAY_ALLOW_TEST_MODE = os.environ.get("HITPAY_ALLOW_TEST_MODE", "0") == "1"
# The shop's default currency. An order in it is paid through PayMongo, and one in SGD through HitPay
# (store.payments.PROVIDERS).
SHOP_CURRENCY = "PHP"
# A pending order can be paid for this long after it was placed. Then expire_unpaid_orders cancels it
# and returns its stock. The one source of that deadline, for both. Like the keys, also read from .env,
# the one file the server and the scheduled job are both known to read.
UNPAID_ORDER_HOURS = int(_env_or_file("UNPAID_ORDER_HOURS", "24") or "24")
if UNPAID_ORDER_HOURS < 1:
    raise ImproperlyConfigured("UNPAID_ORDER_HOURS must be at least 1.")

if not DEBUG:
    for _name, _value, _dev_default in (
        ("DJANGO_SECRET_KEY", SECRET_KEY, DEV_SECRET_KEY),
        ("SSO_CLIENT_SECRET", SSO_CLIENT_SECRET, DEV_SSO_CLIENT_SECRET),
    ):
        if not _value or _value == _dev_default:
            raise ImproperlyConfigured(f"{_name} must be set to a non-default value when DJANGO_DEBUG is off.")
    if PAYMONGO_SECRET_KEY and not is_live_key(PAYMONGO_SECRET_KEY) and not PAYMONGO_ALLOW_TEST_MODE:
        raise ImproperlyConfigured(
            "PAYMONGO_SECRET_KEY must be a live key when DJANGO_DEBUG is off. "
            "Set PAYMONGO_ALLOW_TEST_MODE=1 to run in test mode anyway."
        )
    if HITPAY_API_KEY and not _hitpay_is_live and not HITPAY_ALLOW_TEST_MODE:
        raise ImproperlyConfigured(
            f"HITPAY_API_URL must be {LIVE_API_URL}, with a live key, when DJANGO_DEBUG is off. "
            "Set HITPAY_ALLOW_TEST_MODE=1 to run in test mode anyway."
        )

# One switch for Secure and the __Host- prefix, so one can never be set without the other:
# a browser silently drops a __Host- cookie that is not Secure. __Host- also requires
# Path=/ and no Domain, which are the defaults and are left alone.
SECURE_COOKIES = os.environ.get("DJANGO_SECURE_COOKIES", "0") == "1"
COOKIE_PREFIX = "__Host-" if SECURE_COOKIES else ""
# Earlier releases read these two instead. Ignoring them would quietly drop Secure on upgrade.
for _name in ("SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE"):
    if _name in os.environ and "DJANGO_SECURE_COOKIES" not in os.environ:
        raise ImproperlyConfigured(f"{_name} is no longer read. Set DJANGO_SECURE_COOKIES instead, and unset {_name}.")
CMS_URL_PREFIX = "/cms/"
LEGACY_CMS_DATABASE = os.environ.get("LEGACY_CMS_DATABASE", str(BASE_DIR / "legacy_cms.sqlite3"))

INSTALLED_APPS = [
    "config.admin_site.ShopAdminConfig",  # django.contrib.admin, with Store listed first
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "django_countries",
    "accounts",
    "store",
    "home",
    "wagtail.contrib.forms",
    "wagtail.contrib.redirects",
    "wagtail.embeds",
    "wagtail.sites",
    "accounts.wagtail_users.ShopWagtailUsersConfig",  # wagtail.users, with a group form that keeps Moderators' name
    "wagtail.snippets",
    "wagtail.documents",
    "wagtail.images",
    "wagtail.search",
    "wagtail.admin",
    "wagtail",
    "modelcluster",
    "taggit",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Needs request.user, and request._messages for the message it leaves on rejection.
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.CmsStaffOnlyMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
# Turns payment off for the test suite, whatever the environment or .env holds.
TEST_RUNNER = "config.runner.PaymentOffTestRunner"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],  # project-wide overrides, e.g. admin/pagination.html
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # Each atomic() takes the write lock at BEGIN, so a concurrent writer waits (up to the 5 s
        # timeout) instead of failing at once with "database is locked". Racing address saves then
        # get the cap's 400 rather than a 500. select_for_update() is a no-op on SQLite; the user-row
        # lock in store.addresses is what serialises them on PostgreSQL. Not set on legacy_cms:
        # it is read-only, and BEGIN IMMEDIATE fails on a read-only database.
        "OPTIONS": {"transaction_mode": "IMMEDIATE"},
    },
    # Read-only input for `import_legacy_cms`: a copy of shop-web's old CMS database.
    "legacy_cms": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": LEGACY_CMS_DATABASE,
        # Build the test copy from the models: migrating it runs Wagtail's data migrations,
        # which reach the default database and fail on its half-built content types.
        "TEST": {"MIGRATE": False},
    },
}

# Distinct from shop-web's names: browsers share cookies across ports on one host.
SESSION_COOKIE_NAME = f"{COOKIE_PREFIX}shopapi_sessionid"
SESSION_COOKIE_SECURE = SECURE_COOKIES
CSRF_COOKIE_NAME = f"{COOKIE_PREFIX}shopapi_csrftoken"
CSRF_COOKIE_SECURE = SECURE_COOKIES

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
# Times are stored in UTC (USE_TZ). The admin, the CMS and the payments report's days
# show and group by Manila time, as the storefront does.
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# The admin's own sheets, fonts and icons (static/shop_admin/). runserver serves them as they are.
STATICFILES_DIRS = [BASE_DIR / "static"]
# STORAGES replaces Django's defaults as a whole, so "default" is named too: it is where uploads go.
# With DEBUG off, file names carry a content hash, so a changed sheet is never read from a browser's cache.
# That needs `collectstatic` before the server starts: without its manifest, pages that link static files fail.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
        )
    },
}
# Absolute, so image and document URLs in CMS rich text work on the storefront host too.
MEDIA_URL = f"{SHOP_API_PUBLIC_URL}/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10_000

WAGTAIL_SITE_NAME = "Offsure Shop"
WAGTAILADMIN_BASE_URL = SHOP_API_PUBLIC_URL
WAGTAILDOCS_SERVE_METHOD = "direct"
WAGTAILDOCS_EXTENSIONS = ["csv", "docx", "key", "odt", "pdf", "pptx", "rtf", "txt", "xlsx", "zip"]

REST_FRAMEWORK = {
    # Token only, so logging out (which deletes the token) ends API access at once. A cookie session
    # signed in at /admin/ or /cms/ is not accepted here, which also keeps CSRF off the API.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticatedOrReadOnly",
    ],
    "DEFAULT_PAGINATION_CLASS": "store.pagination.StandardPagination",
    "PAGE_SIZE": 12,
    "DEFAULT_THROTTLE_RATES": {
        "sso": "30/min",
        "addresses": "30/min",
        "account": "30/min",
        "payments": "30/min",
        # Pay and cancel have their own allowances, so neither uses up the other's or the payment check's. Each can
        # make several calls to HitPay, whose limit the whole shop shares.
        "pay": "10/min",
        "cancel": "10/min",
        "payment_webhook": "120/min",
    },
    # Trusted proxies in front of shop-api. With 0, throttles key on REMOTE_ADDR and ignore
    # X-Forwarded-For, which any client can set. Behind N proxies that append to it, set N.
    "NUM_PROXIES": int(os.environ.get("DJANGO_NUM_PROXIES", "0")),
}
