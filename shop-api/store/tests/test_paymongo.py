"""The PayMongo module: reading sessions, signatures, and the client's HTTP and time budget. No network."""
import hashlib
import hmac
import json
from decimal import Decimal

import requests
from django.test import SimpleTestCase

from store.paymongo import (
    Checkout,
    GatewayError,
    LineItem,
    PayMongoClient,
    centavos,
    is_live_key,
    paid_session_id,
    parse_session,
    verify_signature,
)

CHECKOUT_URL = "https://checkout.paymongo.com/cs_abc"


def session_body(*, status: str = "active", payments: list | None = None, intent_status: str | None = None) -> dict:
    """A checkout session shaped as PayMongo's sandbox returned it (works.md, round 5).

    An unpaid session has attributes.status "active". A paid one KEEPS "active": it is paid only
    through payments[] and payment_intent.
    """
    attributes: dict = {"checkout_url": CHECKOUT_URL, "status": status, "payments": payments or []}
    if intent_status is not None:
        attributes["payment_intent"] = {"id": "pi_1", "attributes": {"status": intent_status}}
    return {"data": {"id": "cs_abc", "type": "checkout_session", "attributes": attributes}}


def paid_payment(source_type: str, payment_id: str = "pay_123") -> dict:
    return {"id": payment_id, "type": "payment", "attributes": {"status": "paid", "source": {"type": source_type}}}


class ParseSessionTests(SimpleTestCase):
    def test_an_unpaid_active_session_reads_open(self):
        state = parse_session(session_body(intent_status="awaiting_payment_method"))

        self.assertEqual((state.id, state.checkout_url, state.status, state.method, state.payment_id), ("cs_abc", CHECKOUT_URL, "open", "", ""))

    def test_a_paid_session_whose_top_level_status_is_still_active_reads_paid_with_method_and_payment_id(self):
        for source in ("card", "gcash"):
            with self.subTest(source=source):
                state = parse_session(session_body(status="active", payments=[paid_payment(source)], intent_status="succeeded"))

                self.assertEqual((state.status, state.method, state.payment_id), ("paid", source, "pay_123"))

    def test_an_expired_session_reads_expired(self):
        self.assertEqual(parse_session(session_body(status="expired")).status, "expired")

    def test_a_paid_payment_wins_over_an_expired_top_level_status(self):
        state = parse_session(session_body(status="expired", payments=[paid_payment("gcash")], intent_status="succeeded"))

        self.assertEqual(state.status, "paid")

    def test_a_failed_payment_attempt_does_not_make_the_session_paid(self):
        failed = {"id": "pay_x", "attributes": {"status": "failed", "source": {"type": "card"}}}

        state = parse_session(session_body(payments=[failed], intent_status="awaiting_payment_method"))

        self.assertEqual(state.status, "open")

    def test_a_succeeded_intent_alone_reads_paid_without_a_method(self):
        state = parse_session(session_body(intent_status="succeeded"))

        self.assertEqual((state.status, state.method, state.payment_id), ("paid", "", ""))

    def test_a_method_the_shop_does_not_offer_is_left_blank(self):
        state = parse_session(session_body(payments=[paid_payment("grab_pay")], intent_status="succeeded"))

        self.assertEqual((state.status, state.method), ("paid", ""))

    def test_the_first_paid_payment_is_the_one_read(self):
        payments = [
            {"id": "pay_failed", "attributes": {"status": "failed", "source": {"type": "card"}}},
            paid_payment("gcash", "pay_ok"),
        ]

        state = parse_session(session_body(payments=payments, intent_status="succeeded"))

        self.assertEqual((state.method, state.payment_id), ("gcash", "pay_ok"))

    def test_anything_unreadable_is_a_gateway_error(self):
        for body in (None, [], {}, {"data": {}}, {"data": {"id": "cs_1", "attributes": {}}}, {"data": {"id": 5, "attributes": {"checkout_url": CHECKOUT_URL}}}):
            with self.subTest(body=body), self.assertRaises(GatewayError):
                parse_session(body)

    def test_odd_shapes_below_the_session_read_as_open_not_as_a_crash(self):
        body = {"data": {"id": "cs_1", "attributes": {"checkout_url": CHECKOUT_URL, "payments": "none", "payment_intent": []}}}

        self.assertEqual(parse_session(body).status, "open")


class HelperTests(SimpleTestCase):
    def test_centavos_is_exact_for_prices_binary_floats_get_wrong(self):
        self.assertEqual([centavos(Decimal(p)) for p in ("20.00", "0.29", "19.99", "1234.50")], [2000, 29, 1999, 123450])

    def test_only_sk_live_keys_are_live(self):
        self.assertEqual([is_live_key(k) for k in ("sk_live_x", "sk_test_x", "", "pk_live_x")], [True, False, False, False])


def sign(raw: bytes, secret: str, *, at: int, field: str = "te") -> str:
    digest = hmac.new(secret.encode(), f"{at}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={at},te={digest if field == 'te' else ''},li={digest if field == 'li' else ''}"


class VerifySignatureTests(SimpleTestCase):
    RAW = b'{"data":{}}'
    NOW = 1_800_000_000

    def verify(self, header: str, *, secret: str = "whsk_x", live: bool = False, now: int | None = None) -> bool:
        return verify_signature(self.RAW, header, secret, live=live, now=now or self.NOW)

    def test_a_good_test_signature_passes(self):
        self.assertTrue(self.verify(sign(self.RAW, "whsk_x", at=self.NOW)))

    def test_the_live_signature_is_the_one_checked_under_a_live_key(self):
        self.assertTrue(self.verify(sign(self.RAW, "whsk_x", at=self.NOW, field="li"), live=True))
        self.assertFalse(self.verify(sign(self.RAW, "whsk_x", at=self.NOW, field="te"), live=True))
        self.assertFalse(self.verify(sign(self.RAW, "whsk_x", at=self.NOW, field="li"), live=False))

    def test_a_wrong_secret_or_altered_body_fails(self):
        self.assertFalse(self.verify(sign(self.RAW, "other", at=self.NOW)))
        self.assertFalse(verify_signature(b'{"data":{"x":1}}', sign(self.RAW, "whsk_x", at=self.NOW), "whsk_x", live=False, now=self.NOW))

    def test_no_secret_configured_fails_even_for_a_signature_made_with_an_empty_one(self):
        self.assertFalse(self.verify(sign(self.RAW, "", at=self.NOW), secret=""))

    def test_a_signature_outside_the_five_minute_window_fails(self):
        header = sign(self.RAW, "whsk_x", at=self.NOW)

        self.assertTrue(self.verify(header, now=self.NOW + 300))
        self.assertFalse(self.verify(header, now=self.NOW + 301))
        self.assertFalse(self.verify(header, now=self.NOW - 301))

    def test_malformed_headers_fail(self):
        for header in ("", "garbage", "t=abc,te=00", "t=,te=00", f"te={'0' * 64}", f"t={self.NOW}", f"t={self.NOW},te=", "t=1" + "0" * 20 + ",te=00"):
            with self.subTest(header=header):
                self.assertFalse(self.verify(header))


class PaidSessionIdTests(SimpleTestCase):
    def event(self, kind: str, session_id: object = "cs_1") -> bytes:
        return json.dumps({"data": {"attributes": {"type": kind, "data": {"id": session_id}}}}).encode()

    def test_a_paid_event_names_its_session(self):
        self.assertEqual(paid_session_id(self.event("checkout_session.payment.paid")), "cs_1")

    def test_any_other_event_names_nothing(self):
        self.assertIsNone(paid_session_id(self.event("payment.failed")))

    def test_unreadable_bodies_name_nothing(self):
        for raw in (b"", b"not json", b"[]", b"{}", self.event("checkout_session.payment.paid", session_id=7)):
            with self.subTest(raw=raw):
                self.assertIsNone(paid_session_id(raw))


class FakeResponse:
    def __init__(self, status: int = 200, body: object = None, text: str = "") -> None:
        self.ok = status < 400
        self.status_code = status
        self._body = body
        self.text = text or json.dumps(body)

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHttp:
    """A requests.Session that records its calls and answers from a script."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[dict] = []

    def request(self, method, url, **kwargs):
        self.requests.append({"method": method, "url": url, **kwargs})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


CHECKOUT = Checkout(
    reference="7",
    description="Order #7",
    currency="PHP",
    line_items=(LineItem("Mug", 2, Decimal("12.50")),),
    success_url="http://shop/orders/7/payment/",
    cancel_url="http://shop/orders/7/payment/?from=cancel",
)


class ClientTests(SimpleTestCase):
    def make_client(self, *answers, budget=None, clock=None) -> tuple[PayMongoClient, FakeHttp]:
        http = FakeHttp(*answers)
        kwargs = {"clock": clock} if clock else {}
        return PayMongoClient("sk_test_dummy", "https://api.example/v1/", http, budget=budget, **kwargs), http

    def test_create_posts_the_checkout_in_centavos_with_basic_auth(self):
        client, http = self.make_client(FakeResponse(200, session_body()))

        state = client.create_session(CHECKOUT)

        sent = http.requests[0]
        attributes = sent["json"]["data"]["attributes"]
        self.assertEqual((sent["method"], sent["url"], sent["auth"]), ("POST", "https://api.example/v1/checkout_sessions", ("sk_test_dummy", "")))
        self.assertEqual(attributes["line_items"], [{"name": "Mug", "quantity": 2, "amount": 1250, "currency": "PHP"}])
        self.assertEqual((attributes["reference_number"], attributes["success_url"], attributes["cancel_url"]), ("7", CHECKOUT.success_url, CHECKOUT.cancel_url))
        self.assertEqual(attributes["payment_method_types"], ["card", "gcash", "paymaya"])
        self.assertEqual(state.status, "open")

    def test_a_session_id_is_escaped_in_the_path(self):
        client, http = self.make_client(FakeResponse(200, session_body()))

        client.retrieve_session("cs/../../x")

        self.assertEqual(http.requests[0]["url"], "https://api.example/v1/checkout_sessions/cs%2F..%2F..%2Fx")

    def test_expire_posts_to_the_expire_path(self):
        client, http = self.make_client(FakeResponse(200, session_body(status="expired")))

        state = client.expire_session("cs_abc")

        self.assertEqual((http.requests[0]["method"], http.requests[0]["url"].rsplit("/", 2)[-2:]), ("POST", ["cs_abc", "expire"]))
        self.assertEqual(state.status, "expired")

    def test_every_failure_is_a_gateway_error_that_never_carries_the_key(self):
        cases = {
            "network": requests.ConnectionError("boom"),
            "http": FakeResponse(402, {"errors": [{"detail": "bad"}]}),
            "not json": FakeResponse(200, None, text="<html>"),
            "unreadable": FakeResponse(200, {"data": {}}),
        }
        for name, answer in cases.items():
            with self.subTest(case=name):
                client, _ = self.make_client(answer)

                with self.assertRaises(GatewayError) as caught:
                    client.retrieve_session("cs_abc")

                self.assertNotIn("sk_test_dummy", str(caught.exception))

    def test_without_a_budget_each_call_gets_the_full_timeout(self):
        client, http = self.make_client(FakeResponse(200, session_body()), FakeResponse(200, session_body()))

        client.retrieve_session("cs_abc")
        client.retrieve_session("cs_abc")

        self.assertEqual([r["timeout"] for r in http.requests], [4, 4])

    def test_under_a_budget_connecting_gets_a_short_share_and_the_answer_the_rest(self):
        clock = FakeClock()
        client, http = self.make_client(FakeResponse(200, session_body()), FakeResponse(200, session_body()), budget=4, clock=clock)

        client.retrieve_session("cs_abc")
        clock.now += 2.5
        client.retrieve_session("cs_abc")

        first, second = (r["timeout"] for r in http.requests)
        self.assertEqual(first, (1.0, 3.0))
        self.assertEqual(second, (0.75, 0.75))
        for connect, read in (first, second):
            self.assertLessEqual(connect + read, 4)

    def test_a_spent_budget_fails_without_calling_out(self):
        clock = FakeClock()
        client, http = self.make_client(FakeResponse(200, session_body()), budget=4, clock=clock)
        clock.now += 4

        with self.assertRaises(GatewayError):
            client.retrieve_session("cs_abc")

        self.assertEqual(http.requests, [])

    def test_the_client_knows_its_keys_mode(self):
        self.assertFalse(self.make_client()[0].live)
        self.assertTrue(PayMongoClient("sk_live_x", "https://api.example/v1", FakeHttp(), budget=None).live)
