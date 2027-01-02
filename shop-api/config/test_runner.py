"""The project test runner turns payment off, whatever the environment or shop-api/.env holds."""
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.test.runner import DiscoverRunner

from config.runner import PaymentOffTestRunner, payment_off
from store.models import Order, Payment
from store.payments import get_gateway, payments_enabled


class PaymentOffTests(SimpleTestCase):
    def test_the_suite_is_running_under_this_runner(self):
        self.assertEqual(settings.TEST_RUNNER, "config.runner.PaymentOffTestRunner")

    def test_payment_is_off_in_a_test(self):
        self.assertEqual(settings.PAYMONGO_SECRET_KEY, "")
        self.assertEqual(settings.PAYMONGO_WEBHOOK_SECRET, "")
        self.assertEqual(settings.HITPAY_API_KEY, "")
        self.assertEqual(settings.HITPAY_SALT, "")
        for currency in Order.Currency:
            self.assertFalse(payments_enabled(currency))
        for provider in Payment.Provider:
            self.assertIsNone(get_gateway(provider))

    def test_the_override_beats_a_key_the_settings_hold(self):
        with override_settings(PAYMONGO_SECRET_KEY="sk_test_from_env", PAYMONGO_WEBHOOK_SECRET="whsk_x"):
            with payment_off():
                self.assertEqual(settings.PAYMONGO_SECRET_KEY, "")
                self.assertEqual(settings.PAYMONGO_WEBHOOK_SECRET, "")
                self.assertIsNone(get_gateway(Payment.Provider.PAYMONGO))
            self.assertEqual(settings.PAYMONGO_SECRET_KEY, "sk_test_from_env")

    def test_the_runner_switches_it_off_for_the_run_and_restores_the_settings_after(self):
        with override_settings(PAYMONGO_SECRET_KEY="sk_test_from_env", PAYMONGO_WEBHOOK_SECRET="whsk_x"):
            runner = PaymentOffTestRunner()
            # This process is already inside a test environment, so Django's own half of the set-up is stubbed.
            with mock.patch.object(DiscoverRunner, "setup_test_environment"), mock.patch.object(
                DiscoverRunner, "teardown_test_environment"
            ):
                runner.setup_test_environment()
                try:
                    self.assertEqual(settings.PAYMONGO_SECRET_KEY, "")
                    self.assertEqual(settings.PAYMONGO_WEBHOOK_SECRET, "")
                finally:
                    runner.teardown_test_environment()
            self.assertEqual(settings.PAYMONGO_SECRET_KEY, "sk_test_from_env")

    def test_a_spawned_parallel_worker_turns_payment_off_too(self):
        from config.runner import PaymentOffParallelTestSuite, turn_payment_off_in_worker

        self.assertIs(PaymentOffParallelTestSuite.process_setup, turn_payment_off_in_worker)
        self.assertIs(PaymentOffTestRunner.parallel_test_suite, PaymentOffParallelTestSuite)
        with override_settings(PAYMONGO_SECRET_KEY="sk_test_from_env"):
            turn_payment_off_in_worker()
            self.assertEqual(settings.PAYMONGO_SECRET_KEY, "")
