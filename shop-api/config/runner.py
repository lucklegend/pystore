"""The test runner. Payment is off in every test, whatever the environment or shop-api/.env holds.

Otherwise a developer's own key would turn payment on for the suite, change what existing tests see,
and send real calls to PayMongo or HitPay with that key. A test that needs payment on turns it on itself with
override_settings, and passes in a fake gateway.
"""
import django
from django.test.runner import DiscoverRunner, ParallelTestSuite
from django.test.utils import override_settings


def payment_off() -> override_settings:
    return override_settings(PAYMONGO_SECRET_KEY="", PAYMONGO_WEBHOOK_SECRET="", HITPAY_API_KEY="", HITPAY_SALT="")


def turn_payment_off_in_worker() -> None:
    # A spawned worker (--parallel on Windows and macOS) loads settings afresh, without the parent's
    # override. Django sets itself up again after this, which is then a no-op.
    django.setup()
    payment_off().enable()


class PaymentOffParallelTestSuite(ParallelTestSuite):
    process_setup = turn_payment_off_in_worker


class PaymentOffTestRunner(DiscoverRunner):
    parallel_test_suite = PaymentOffParallelTestSuite

    def setup_test_environment(self, **kwargs) -> None:
        super().setup_test_environment(**kwargs)
        self.payment_off = payment_off()
        self.payment_off.enable()

    def teardown_test_environment(self, **kwargs) -> None:
        self.payment_off.disable()
        super().teardown_test_environment(**kwargs)
