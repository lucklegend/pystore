"""Paying for an order from the storefront: checkout hand-off, Pay now, the return page, and what each shows.

The API is the autospecced fake from helpers; nothing here reaches shop-api or PayMongo.
"""
from datetime import datetime, timezone

from django.contrib import messages as django_messages

from storefront.api import ApiError
from storefront.views.shop import (
    PAYMENT_ATTEMPTS_THROTTLED,
    PAYMENT_CHECK_FAILED,
    PAYMENT_CHECKS_THROTTLED,
    PAYMENT_START_FAILED,
    https_checkout_url,
    payment_state,
)

from .helpers import CHECKOUT_URL, STAFF, StorefrontTestCase, address, order, page, product

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
ALICE = {"username": "alice"}
PAID = {"status": "paid", "method": "gcash", "paid_at": "2099-01-03T03:04:05Z", "provider_payment_id": "pay_abc123", "refunded_at": None}
REFUNDED = {**PAID, "refunded_at": "2099-01-05T03:04:05Z"}


class HttpsCheckoutUrlTests(StorefrontTestCase):
    def test_accepts_only_a_usable_https_url(self):
        cases = {
            "https://checkout.paymongo.com/cs_1": True,
            "http://checkout.paymongo.com/cs_1": False,
            "javascript:alert(1)": False,
            "https://": False,
            "//evil.example/x": False,
            "": False,
        }
        for url, accepted in cases.items():
            with self.subTest(url=url):
                self.assertEqual(https_checkout_url({"checkout_url": url}) == url, accepted)

    def test_anything_but_an_object_with_a_string_url_is_none(self):
        for answer in (None, [], "https://x.example/", {}, {"checkout_url": None}, {"checkout_url": 5}):
            with self.subTest(answer=answer):
                self.assertIsNone(https_checkout_url(answer))


class PaymentStateTests(StorefrontTestCase):
    def test_pending_own_order_before_its_deadline_is_payable(self):
        state = payment_state(order(pay_by="2026-06-01T12:00:01Z"), ALICE, NOW)

        self.assertEqual(state, {"overdue": False, "payable": True, "settled": False})

    def test_the_deadline_itself_is_overdue(self):
        state = payment_state(order(pay_by="2026-06-01T12:00:00Z"), ALICE, NOW)

        self.assertEqual(state, {"overdue": True, "payable": False, "settled": False})

    def test_someone_elses_order_is_not_payable_even_for_staff(self):
        state = payment_state(order(), {"username": STAFF["username"]}, NOW)

        self.assertFalse(state["payable"])

    def test_an_order_that_is_not_pending_is_never_overdue_or_payable(self):
        for status in ("paid", "shipped", "cancelled"):
            with self.subTest(status=status):
                state = payment_state(order(status=status, pay_by=None), ALICE, NOW)

                self.assertEqual(state, {"overdue": False, "payable": False, "settled": False})

    def test_a_pending_order_holding_a_paid_payment_is_settled_and_not_payable(self):
        paid = {"status": "paid", "method": "gcash", "paid_at": "2026-06-01T11:00:00Z"}

        state = payment_state(order(pay_by="2026-06-01T12:00:01Z", payment=paid), ALICE, NOW)

        self.assertEqual(state, {"overdue": False, "payable": False, "settled": True})

    def test_an_open_payment_on_a_pending_order_is_not_settled(self):
        state = payment_state(order(payment={"status": "open", "method": "", "paid_at": None}), ALICE, NOW)

        self.assertEqual(state, {"overdue": False, "payable": True, "settled": False})

    def test_an_unreadable_deadline_does_not_make_an_order_overdue(self):
        self.assertFalse(payment_state(order(pay_by="soon"), ALICE, NOW)["overdue"])

    def test_a_pending_order_whose_paid_payment_was_refunded_is_not_settled_and_can_be_paid_again(self):
        refunded = {**PAID, "refunded_at": "2026-06-01T11:30:00Z"}

        state = payment_state(order(pay_by="2026-06-01T12:00:01Z", payment=refunded), ALICE, NOW)

        self.assertEqual(state, {"overdue": False, "payable": True, "settled": False})


class CheckoutPaymentTests(StorefrontTestCase):
    def place(self):
        self.log_in()
        self.fill_cart({1: 2})
        self.api.create_order.return_value = order(42)
        return self.client.post("/shop/checkout/", {"delivery_address": "5"})

    def test_a_started_payment_sends_the_shopper_to_the_https_checkout_page(self):
        response = self.place()

        self.assertRedirects(response, CHECKOUT_URL, status_code=303, fetch_redirect_response=False)

    def test_a_non_https_checkout_url_is_not_followed(self):
        self.api.start_payment.return_value = {"checkout_url": "http://checkout.example/cs_1"}

        response = self.place()

        self.assertRedirects(response, "/shop/orders/42/", status_code=303, fetch_redirect_response=False)
        self.assertIn("Order #42 is placed, but we couldn't start payment.", self.messages(response)[0])

    def test_a_payment_that_fails_to_start_keeps_the_placed_order_and_says_it_can_be_paid_later(self):
        self.api.start_payment.side_effect = ApiError(503, {"detail": "The payment service didn't respond."})

        response = self.place()

        self.assertRedirects(response, "/shop/orders/42/", status_code=303, fetch_redirect_response=False)
        self.assertEqual(
            self.messages(response),
            ["Order #42 is placed, but we couldn't start payment. You can pay from this page."],
        )
        self.assertEqual(self.cart(), {})

    def test_a_refusal_from_the_api_is_shown_as_its_reason(self):
        self.api.start_payment.side_effect = ApiError(400, {"detail": "Orders under ₱20.00 can't be paid online."})

        response = self.place()

        self.assertIn("Orders under ₱20.00 can't be paid online.", self.messages(response)[0])


class OrderPayTests(StorefrontTestCase):
    def pay(self):
        self.log_in()
        return self.client.post("/shop/orders/7/pay/")

    def test_sends_the_shopper_to_checkout_with_a_303(self):
        response = self.pay()

        self.api.start_payment.assert_called_once_with(7)
        self.assertRedirects(response, CHECKOUT_URL, status_code=303, fetch_redirect_response=False)

    def test_a_refusal_is_shown_verbatim_on_the_order_page(self):
        self.api.start_payment.side_effect = ApiError(400, {"detail": "This order is past its time to pay."})

        response = self.pay()

        self.assertRedirects(response, "/shop/orders/7/", status_code=303, fetch_redirect_response=False)
        self.assertEqual(self.messages(response), ["This order is past its time to pay."])

    def test_a_503_shows_the_storefronts_own_words_not_the_apis(self):
        self.api.start_payment.side_effect = ApiError(503, {"detail": "PayMongo said sk_test_leak"})

        response = self.pay()

        self.assertEqual(self.messages(response), [PAYMENT_START_FAILED])

    def test_throttling_has_its_own_message(self):
        self.api.start_payment.side_effect = ApiError(429, {})

        response = self.pay()

        self.assertEqual(self.messages(response), [PAYMENT_ATTEMPTS_THROTTLED])

    def test_a_non_https_url_from_the_api_is_not_followed(self):
        self.api.start_payment.return_value = {"checkout_url": "http://evil.example/"}

        response = self.pay()

        self.assertRedirects(response, "/shop/orders/7/", status_code=303, fetch_redirect_response=False)
        self.assertEqual(self.messages(response), [PAYMENT_START_FAILED])

    def test_a_missing_order_is_a_404(self):
        self.api.start_payment.side_effect = ApiError(404, {})

        self.assertEqual(self.pay().status_code, 404)

    def test_only_post_is_accepted(self):
        self.log_in()

        self.assertEqual(self.client.get("/shop/orders/7/pay/").status_code, 405)
        self.api.start_payment.assert_not_called()


class PaymentReturnTests(StorefrontTestCase):
    def come_back(self, checked: dict, query: str = ""):
        self.log_in()
        self.api.check_payment.return_value = checked
        return self.client.get(f"/shop/orders/7/payment/{query}")

    def test_a_paid_order_says_thanks_whatever_the_url_claims(self):
        response = self.come_back(order(7, status="paid", pay_by=None), "?from=cancel&status=pending")

        self.assertRedirects(response, "/shop/orders/7/", status_code=303, fetch_redirect_response=False)
        self.assertEqual(self.messages(response), ["Thanks! Order #7 is paid."])

    def test_an_unpaid_order_is_never_reported_paid_because_the_url_says_so(self):
        response = self.come_back(order(7), "?status=paid&paid=1")

        self.assertNotIn("Thanks", self.messages(response)[0])
        self.assertIn("We haven't received your payment for order #7 yet.", self.messages(response)[0])

    def test_a_pending_order_holding_a_paid_payment_says_the_payment_was_received(self):
        paid = {"status": "paid", "method": "gcash", "paid_at": "2026-06-01T11:00:00Z"}
        for query in ("", "?from=cancel"):
            with self.subTest(query=query):
                response = self.come_back(order(7, payment=paid), query)

                # The client's session keeps the earlier subtest's flash, so only the newest one is read.
                self.assertEqual(
                    self.messages(response)[-1],
                    "We've received your payment for order #7. We're checking the order and will update it soon.",
                )

    def test_leaving_the_payment_page_has_its_own_wording(self):
        response = self.come_back(order(7), "?from=cancel")

        self.assertEqual(
            self.messages(response), ["You left the payment page. Order #7 is still waiting for payment."]
        )

    def test_a_cancelled_order_that_took_money_promises_a_refund(self):
        paid = order(7, status="cancelled", pay_by=None, payment={"status": "paid", "method": "card", "paid_at": None})

        response = self.come_back(paid)

        self.assertEqual(self.messages(response), ["Order #7 was cancelled, and we'll refund your payment."])
        self.assertEqual([m.level for m in django_messages.get_messages(response.wsgi_request)], [django_messages.WARNING])

    def test_a_cancelled_order_whose_payment_was_refunded_says_so_as_information(self):
        refunded = order(7, status="cancelled", pay_by=None, payment=REFUNDED)

        response = self.come_back(refunded)

        self.assertEqual(self.messages(response), ["Order #7 was cancelled, and your payment has been refunded."])
        self.assertEqual([m.level for m in django_messages.get_messages(response.wsgi_request)], [django_messages.INFO])

    def test_a_pending_order_whose_payment_was_refunded_is_still_waiting_for_payment(self):
        response = self.come_back(order(7, payment=REFUNDED))

        self.assertIn("We haven't received your payment for order #7 yet.", self.messages(response)[0])

    def test_a_cancelled_unpaid_order_says_there_is_nothing_to_pay(self):
        response = self.come_back(order(7, status="cancelled", pay_by=None))

        self.assertEqual(self.messages(response), ["Order #7 was cancelled, so there's nothing to pay."])

    def fail_check(self, status: int):
        self.log_in()
        self.api.check_payment.side_effect = ApiError(status, {})
        return self.client.get("/shop/orders/7/payment/")

    def test_a_failed_check_shows_the_storefronts_words_and_goes_to_the_order(self):
        response = self.fail_check(503)

        self.assertRedirects(response, "/shop/orders/7/", status_code=303, fetch_redirect_response=False)
        self.assertEqual(self.messages(response), [PAYMENT_CHECK_FAILED])

    def test_a_throttled_check_has_its_own_message(self):
        self.assertEqual(self.messages(self.fail_check(429)), [PAYMENT_CHECKS_THROTTLED])

    def test_a_missing_order_is_a_404(self):
        self.log_in()
        self.api.check_payment.side_effect = ApiError(404, {})

        self.assertEqual(self.client.get("/shop/orders/7/payment/").status_code, 404)

    def test_requires_login(self):
        response = self.client.get("/shop/orders/7/payment/")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/login/", response["Location"])
        self.api.check_payment.assert_not_called()


class OrderPageTests(StorefrontTestCase):
    def show(self, shown: dict, user=None):
        self.log_in(*([user] if user else []))
        self.api.get_order.return_value = shown
        return self.client.get("/shop/orders/7/").content.decode()

    def test_a_payable_order_offers_pay_now_with_the_total_in_pesos(self):
        html = self.show(order(7))

        self.assertIn("Pay now", html)
        self.assertIn("You'll pay ₱20.00 on PayMongo", html)
        self.assertIn("Pay by", html)

    def test_pay_by_shows_in_manila_time_from_a_trailing_z_instant(self):
        # 2099-01-03 03:04 UTC is 11:04 AM in Manila.
        self.assertIn("3 Jan 2099, 11:04 AM", self.show(order(7)))

    def test_an_overdue_order_shows_no_pay_now(self):
        html = self.show(order(7, pay_by="2020-01-01T00:00:00Z"))

        self.assertNotIn("Pay now", html)
        self.assertIn("The time to pay ran out", html)

    def test_staff_viewing_someone_elses_order_get_no_pay_now(self):
        self.assertNotIn("Pay now", self.show(order(7), user=STAFF))

    def test_an_open_session_offers_a_check_link(self):
        html = self.show(order(7, payment={"status": "open", "method": "", "paid_at": None}))

        self.assertIn("Payment started but not received yet.", html)
        self.assertIn("/shop/orders/7/payment/", html)

    def test_a_paid_order_names_the_method_and_time(self):
        paid = order(
            7, status="paid", pay_by=None,
            payment={"status": "paid", "method": "gcash", "paid_at": "2099-01-03T03:04:05Z"},
        )

        html = self.show(paid)

        self.assertIn("Paid by GCash on", html)
        self.assertNotIn("Pay now", html)

    def test_an_unknown_method_is_left_out_rather_than_shown_raw(self):
        paid = order(7, status="paid", pay_by=None, payment={"status": "paid", "method": "", "paid_at": None})

        html = self.show(paid)

        self.assertIn("Paid.", html)
        self.assertNotIn("Paid by", html)

    def test_a_cancelled_order_that_took_money_says_it_will_be_refunded(self):
        paid = order(7, status="cancelled", pay_by=None, payment={"status": "paid", "method": "card", "paid_at": None})

        self.assertIn("we&#x27;ll refund your payment", self.show(paid).replace("'", "&#x27;"))

    def test_a_pending_order_holding_a_paid_payment_offers_no_pay_and_says_it_was_received(self):
        paid = {"status": "paid", "method": "gcash", "paid_at": "2099-01-03T03:04:05Z"}

        html = self.show(order(7, payment=paid))

        self.assertIn("We&#x27;ve received your payment. We&#x27;re checking this order", html.replace("'", "&#x27;"))
        self.assertNotIn("Pay now", html)
        self.assertNotIn("Not paid yet", html)
        self.assertNotIn("Check for your payment", html)

    def test_a_paid_order_shows_the_paymongo_reference(self):
        html = self.show(order(7, status="paid", pay_by=None, payment=PAID))

        self.assertIn('PayMongo reference: <span class="reference">pay_abc123</span>', html)
        self.assertNotIn("Refunded on", html)

    def test_a_pending_order_holding_a_paid_payment_shows_the_reference(self):
        html = self.show(order(7, payment=PAID))

        self.assertIn('<span class="reference">pay_abc123</span>', html)

    def test_a_shipped_order_with_a_refunded_payment_says_when_and_keeps_the_reference(self):
        html = self.show(order(7, status="shipped", pay_by=None, payment=REFUNDED))

        self.assertRegex(html, r"Paid by GCash on .*?3 Jan 2099, 11:04 AM.*?\. Refunded on .*?5 Jan 2099, 11:04 AM")
        self.assertIn('<span class="reference">pay_abc123</span>', html)

    def test_a_cancelled_order_with_a_refunded_payment_has_no_warning_box(self):
        html = self.show(order(7, status="cancelled", pay_by=None, payment=REFUNDED))

        self.assertNotIn("we&#x27;ll refund", html.replace("'", "&#x27;"))
        self.assertNotIn("message warning", html)
        self.assertIn("Refunded on", html)
        self.assertIn('<span class="reference">pay_abc123</span>', html)

    def test_a_cancelled_order_still_owed_a_refund_keeps_the_warning_box_and_the_reference(self):
        html = self.show(order(7, status="cancelled", pay_by=None, payment=PAID))

        self.assertIn("message warning", html)
        self.assertIn('<span class="reference">pay_abc123</span>', html)

    def test_a_pending_order_whose_payment_was_refunded_can_be_paid_again_and_says_so(self):
        html = self.show(order(7, payment=REFUNDED))

        self.assertIn("Pay now", html)
        self.assertIn("Not paid yet.", html)
        self.assertRegex(html, r"Your last payment was refunded on .*?5 Jan 2099, 11:04 AM.*?\. PayMongo reference: ")
        self.assertIn('<span class="reference">pay_abc123</span>', html)

    def test_no_reference_line_without_an_id_or_for_an_open_or_unpaid_payment(self):
        for shown in (
            order(7, status="paid", pay_by=None, payment={**PAID, "provider_payment_id": ""}),
            order(7, payment={"status": "open", "method": "", "paid_at": None, "provider_payment_id": "", "refunded_at": None}),
            order(7, payment={"status": "open", "method": "", "paid_at": None, "provider_payment_id": "pay_x", "refunded_at": None}),
            order(7, status="cancelled", pay_by=None, payment=None),
            order(7),
        ):
            with self.subTest(payment=shown["payment"]):
                self.assertNotIn("PayMongo reference", self.show(shown))

    def test_a_reference_is_escaped(self):
        html = self.show(order(7, status="paid", pay_by=None, payment={**PAID, "provider_payment_id": "pay_<b>x</b>"}))

        self.assertIn("pay_&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("pay_<b>", html)

    def test_order_list_offers_pay_only_on_payable_orders(self):
        self.log_in()
        self.api.list_orders.return_value = page(
            [order(7), order(8, pay_by="2020-01-01T00:00:00Z"), order(9, status="paid", pay_by=None)]
        )

        orders = self.client.get("/shop/orders/").context["orders"]

        self.assertEqual({o["id"]: o["payable"] for o in orders}, {7: True, 8: False, 9: False})

    def test_order_list_offers_no_pay_on_a_pending_order_holding_a_paid_payment(self):
        self.log_in()
        paid = {"status": "paid", "method": "gcash", "paid_at": "2099-01-03T03:04:05Z"}
        self.api.list_orders.return_value = page([order(7, payment=paid)])

        response = self.client.get("/shop/orders/")

        self.assertNotContains(response, "Pay for order #7")


class CartMinimumTests(StorefrontTestCase):
    def cart_page(self, price: str, quantity: int) -> str:
        self.log_in()
        self.api.list_products.return_value = page([product(1, price=price, stock=50)])
        self.api.list_addresses.return_value = [address(1, is_default=True)]
        self.fill_cart({1: quantity})
        return self.client.get("/shop/cart/").content.decode()

    def test_below_the_minimum_disables_place_order_and_says_why(self):
        html = self.cart_page("9.99", 2)

        self.assertIn("Orders under ₱20.00 can't be paid online.", html)
        self.assertRegex(html, r'id="place-order"[^>]*\bdisabled\b')

    def test_at_the_minimum_place_order_is_enabled(self):
        html = self.cart_page("10.00", 2)

        self.assertNotIn("can't be paid online", html)
        self.assertNotRegex(html, r'id="place-order"[^>]*\bdisabled\b')

    def test_payment_off_has_no_minimum_and_no_paymongo_line(self):
        self.api.payment_terms.return_value = {"enabled": False, "currency": "PHP", "minimum_total": None}

        html = self.cart_page("9.99", 2)

        self.assertNotIn("can't be paid online", html)
        self.assertNotRegex(html, r'id="place-order"[^>]*\bdisabled\b')
        self.assertNotIn("PayMongo's secure page", html)
        self.assertNotIn("pay-hint", html)

    def test_the_minimum_comes_from_shop_api(self):
        self.api.payment_terms.return_value = {"enabled": True, "currency": "PHP", "minimum_total": "50.00"}

        html = self.cart_page("20.00", 2)

        self.assertIn("Orders under ₱50.00 can't be paid online.", html)
        self.assertRegex(html, r'id="place-order"[^>]*\bdisabled\b')

    def test_terms_unavailable_assumes_payment_on_with_no_minimum(self):
        self.api.payment_terms.side_effect = ApiError(503, {})

        html = self.cart_page("1.00", 1)

        self.assertNotIn("can't be paid online", html)
        self.assertNotRegex(html, r'id="place-order"[^>]*\bdisabled\b')
        self.assertIn("PayMongo's secure page", html)

    def test_terms_are_fetched_once_for_any_cart_since_the_shipping_picker_needs_them(self):
        self.api.list_products.return_value = page([product(1, price="9.99", stock=50)])
        self.fill_cart({1: 1})
        self.client.get("/shop/cart/")
        self.log_in()
        self.fill_cart({})
        self.client.get("/shop/cart/")

        self.api.payment_terms.assert_called_once_with()
