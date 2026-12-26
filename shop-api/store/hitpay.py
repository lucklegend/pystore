"""HitPay's Payment Requests API and its webhook signatures.

Every HitPay-specific URL, field name, header and status value lives in this module, so a correction
touches only this file. Callers get the same SessionState as from store.paymongo, and no HitPay JSON.
The session id is HitPay's payment request id.

The facts here were read in HitPay's docs (https://docs.hitpayapp.com) on 2026-12-25 and haven't been tried
against its sandbox. What the docs don't say is marked "Unverified" where it is used, and must be checked
before live keys go in.
"""
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import requests

from .paymongo import (
    CONNECT_SECONDS,
    TIMEOUT_SECONDS,
    Checkout,
    GatewayError,
    NoAnswer,
    SessionGone,
    SessionState,
    SessionUnclear,
    field,
)

LIVE_API_URL = "https://api.hit-pay.com"
# The sandbox has an account and keys of its own.
SANDBOX_API_URL = "https://api.sandbox.hit-pay.com"
CURRENCY = "SGD"
# PayNow's smallest payment, in SGD. The API itself refuses 0.30 and under.
# Unverified: the smallest card payment, which the docs don't give.
MINIMUM_AMOUNT = Decimal("0.50")
# HitPay's names for card and PayNow, as a payment's payment_type gives them.
PAYMENT_METHODS = ("card", "paynow_online")
SIGNATURE_HEADER = "Hitpay-Signature"
# The statuses of a payment request that can no longer be paid.
ENDED_STATUSES = ("expired", "canceled", "inactive")
# The statuses of a payment that took no money, and of one that may still take it. Any other, known or not, is money
# taken: succeeded, succeeded_manually, refunded or partially_refunded.
NO_MONEY_STATUSES = ("failed", "canceled", "void", "requires_payment_method")
IN_PROGRESS_STATUSES = ("pending", "requires_customer_action")
# Stands for a payment that took money when HitPay gives no id for it.
UNLISTED = "unlisted"
# More than any one payment, and within Payment.received_amount.
AMOUNT_LIMIT = Decimal(10) ** 10
# HitPay says a PayNow code can't be cancelled, and that a shop should wait 10 to 15 minutes for one already scanned.
# Unverified: read in a search summary of its docs, not on the page.
LATE_PAYMENT_WINDOW = timedelta(minutes=15)


def is_live_url(base_url: str) -> bool:
    """Whether this is the live address. Any but HitPay's own two is a ValueError, never taken for test mode."""
    # config.settings calls this at startup, so this module must not import Django.
    # The docs give no way to tell a live key from a sandbox one, but each works only at its own address.
    if base_url not in (LIVE_API_URL, SANDBOX_API_URL):
        raise ValueError(f"must be {LIVE_API_URL} or {SANDBOX_API_URL}, with no path such as /v1")
    return base_url == LIVE_API_URL


def is_sendable_key(api_key: str) -> bool:
    """Whether the key is visible ASCII, which is all a header can carry safely."""
    return re.fullmatch(r"[!-~]+", api_key) is not None


class HitPayClient:
    """Payment requests, called with the API key. The HTTP session is passed in, so tests can fake it."""

    # Payment.Provider.HITPAY's value, spelled out since this module must not import Django.
    provider = "hitpay"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        http: requests.Session,
        *,
        budget: float | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url
        self.http = http
        # HitPay answers "Invalid Business API Key" when X-Requested-With is missing.
        self.headers = {"X-BUSINESS-API-KEY": api_key, "X-Requested-With": "XMLHttpRequest"}
        self.live = is_live_url(base_url)
        self.clock = clock
        # The clock reading at which the budget runs out, or None for no budget.
        self.deadline = None if budget is None else clock() + budget

    def create_session(self, checkout: Checkout) -> SessionState:
        """Ask for the line items' total in one amount, since a payment request takes no line items.

        HitPay has no cancel address, so checkout.cancel_url isn't sent. It adds `reference` and `status`
        to the success address, which anyone can forge and nothing should read.
        """
        total = sum((item.amount * item.quantity for item in checkout.line_items), Decimal(0))
        if checkout.currency != CURRENCY or total <= 0:
            raise GatewayError(f"HitPay is only asked for {CURRENCY}, and for more than zero.")
        # payment_methods is left out, so the page offers every method the HitPay account has on for the
        # currency. Naming one the account lacks would have the whole request refused.
        body = self.call(
            "POST",
            "/v1/payment-requests",
            {
                "amount": f"{total:.2f}",
                "currency": checkout.currency,
                "purpose": checkout.description,
                "reference_number": checkout.reference,
                "redirect_url": checkout.success_url,
                "allow_repeated_payments": "false",
                # HitPay emails the receipt; the shop sends none of its own.
                # Unverified: that it goes to the email the shopper types on HitPay's page.
                "send_email": "true",
                "send_sms": "false",
            },
        )
        # The reference too: a payment is matched to its order by it, so one HitPay didn't keep is refused here,
        # before any money is taken.
        if money(body) != (total, checkout.currency) or field(body, "reference_number") != checkout.reference:
            raise GatewayError("HitPay's payment request isn't for the amount, currency and order asked for.")
        return parse_request(body)

    def retrieve_session(self, session_id: str) -> SessionState:
        """Read the request. One HitPay doesn't have is SessionGone, never "expired".

        HitPay answers the same for a request expire_session deleted and for one made by another HitPay account,
        and either may have been paid. The caller knows whether this shop deleted it.
        """
        body = self.call("GET", request_path(session_id), session_id=session_id)
        if field(body, "id") != session_id:
            raise GatewayError(f"HitPay answered with another payment request than {session_id}.")
        return parse_request(body)

    def expire_session(self, session_id: str) -> SessionState:
        """Delete the request, which HitPay refuses once it is completed. One HitPay doesn't have is SessionGone.

        A deleted request can't be asked about again. Unverified: that a PayNow code already on the shopper's
        screen can't be paid after this. If it can, only the webhook tells of it.
        """
        body = self.call("DELETE", request_path(session_id), session_id=session_id)
        if field(body, "success") is not True:
            raise GatewayError(f"HitPay didn't confirm that payment request {session_id} was deleted.")
        return SessionState(session_id, checkout_url="", status="expired", method="", payment_id="")

    def call(
        self, method: str, path: str, form: dict[str, str] | None = None, *, session_id: str | None = None
    ) -> object:
        response = self.send(method, path, form)
        if session_id is not None and is_gone(response, session_id):
            raise SessionGone(f"{method} {path}: HitPay has no such payment request")
        return read_json(response, f"{method} {path}")

    def send(self, method: str, path: str, form: dict[str, str] | None = None) -> requests.Response:
        timeout = self.timeout(f"{method} {path}")
        try:
            return self.http.request(
                method,
                self.base_url + path,
                data=form,
                headers=self.headers,
                timeout=timeout,
                # requests would send the key's header on to wherever a redirect points.
                allow_redirects=False,
            )
        except (requests.exceptions.InvalidHeader, UnicodeError):
            # The error quotes the header, which is the key, and callers log the message.
            raise GatewayError(f"{method} {path}: the API key can't be sent as a header") from None
        except (requests.Timeout, requests.ConnectionError) as error:
            raise NoAnswer(f"{method} {path}: {error}") from error
        except requests.RequestException as error:
            raise GatewayError(f"{method} {path}: {error}") from error

    def timeout(self, what: str) -> float | tuple[float, float]:
        """The next call's timeout, shared out as PayMongoClient.timeout explains."""
        if self.deadline is None:
            return TIMEOUT_SECONDS
        left = self.deadline - self.clock()
        if left <= 0:
            raise GatewayError(f"{what}: no time left for this request")
        connect = min(CONNECT_SECONDS, left / 2)
        return (connect, left - connect)


def request_path(session_id: str) -> str:
    return f"/v1/payment-requests/{quote(session_id, safe='')}"


def read_json(response: requests.Response, what: str) -> object:
    # Not response.ok, which counts a redirect as a success.
    if not 200 <= response.status_code < 300:
        # HitPay's error body names the field it refused, which the works-check needs to see.
        raise GatewayError(f"{what}: HTTP {response.status_code} {response.text[:500]}")
    try:
        return response.json()
    except ValueError as error:
        raise GatewayError(f"{what}: the answer isn't JSON") from error


def is_gone(response: requests.Response, session_id: str) -> bool:
    """Whether this is HitPay's own answer that it has no such payment request.

    Any other 404, such as one from a wrong base URL, says nothing about the request.
    Unverified: that a deleted request is answered this way, as an unknown one is.
    """
    if response.status_code != 404:
        return False
    try:
        message = field(response.json(), "message")
    except ValueError:
        return False
    return isinstance(message, str) and "PaymentRequest]" in message and message.endswith(f" {session_id}")


def money(resource: object) -> tuple[Decimal, str] | None:
    """The amount and upper-case currency of a payment request or a payment.

    None if either is unreadable, or if the amount isn't above zero, in whole cents and below AMOUNT_LIMIT.

    HitPay writes a currency in either case, "SGD" on a request and "sgd" on its payment.
    """
    amount = field(resource, "amount")
    currency = field(resource, "currency")
    if not isinstance(amount, str) or not isinstance(currency, str) or not re.fullmatch("[A-Za-z]{3}", currency):
        return None
    try:
        value = Decimal(amount)
    except InvalidOperation:
        return None
    if not value.is_finite() or not 0 < value < AMOUNT_LIMIT or value != round(value, 2):
        return None
    return value, currency.upper()


def money_taken(payments: Iterable[object]) -> list[object]:
    return [
        payment
        for payment in payments
        if field(payment, "status") not in (*NO_MONEY_STATUSES, *IN_PROGRESS_STATUSES)
    ]


def payment_ids(taken: Iterable[object]) -> frozenset[str]:
    """The ids of the payments that took money. Never empty, so that money HitPay doesn't list still has a name."""
    ids = [field(payment, "id") for payment in taken]
    return frozenset(value if isinstance(value, str) else UNLISTED for value in ids) or frozenset({UNLISTED})


def parse_request(body: object) -> SessionState:
    """Read a payment request. A status this module doesn't know is a GatewayError, never a guess.

    "expired" lets the order be cancelled, so it is answered only when no payment took money or still may. A payment
    in progress is reported beside the status.
    """
    session_id = field(body, "id")
    checkout_url = field(body, "url")
    if not isinstance(session_id, str) or not isinstance(checkout_url, str):
        raise GatewayError("The payment request has no id or url.")

    status = field(body, "status")
    # Left out while there are none.
    payments = field(body, "payments") or []
    if not isinstance(payments, list):
        raise GatewayError(f"Payment request {session_id} has an unreadable list of payments.")
    in_progress = any(field(payment, "status") in IN_PROGRESS_STATUSES for payment in payments)
    taken = money_taken(payments)
    # An abandoned attempt may be listed beside the payment. A refunded payment has another status, and two succeeded
    # ones mean the shopper paid twice.
    # Unverified: that a completed request always lists its payment when fetched, as its webhook does.
    if status == "completed" and [field(payment, "status") for payment in taken] == ["succeeded"]:
        return paid_state(session_id, checkout_url, body, taken[0])

    ended = status in ("completed", *ENDED_STATUSES) and not in_progress
    # Unverified: whether a failed request can be tried again, so it isn't called ended.
    state = SessionState(
        session_id,
        checkout_url,
        "expired" if ended else "failed",
        method="",
        payment_id="",
        in_progress=in_progress,
    )
    if status == "completed" or taken:
        raise SessionUnclear(
            f"Payment request {session_id} is {status!r}, but doesn't hold exactly one payment in full.",
            payment_ids=payment_ids(taken),
            state=state,
        )
    if status == "pending":
        return replace(state, status="open")
    if status != "failed" and status not in ENDED_STATUSES:
        raise GatewayError(f"Payment request {session_id} has an unknown status {status!r}.")
    return state


def paid_state(session_id: str, checkout_url: str, body: object, payment: object) -> SessionState:
    """The state of a completed request, with the money its succeeded payment took.

    That is the payment's own amount, not the request's: a fee or a currency conversion would make them differ.
    Nothing here says it is the right amount. store.payments compares it with what the order was for, and an amount
    left as None never matches.
    """
    amount, currency = money(payment) or (None, "")
    reference = field(body, "reference_number")
    payment_type = field(payment, "payment_type")
    payment_id = field(payment, "id")
    return SessionState(
        session_id,
        checkout_url,
        "paid",
        method=payment_type if isinstance(payment_type, str) and payment_type in PAYMENT_METHODS else "",
        payment_id=payment_id if isinstance(payment_id, str) else "",
        amount=amount,
        currency=currency,
        reference=reference if isinstance(reference, str) else "",
    )


def verify_signature(raw: bytes, header: str, salt: str) -> bool:
    """True when `header` is the HMAC-SHA256, in hex, of the raw request body keyed with `salt`.

    The salt is the webhook endpoint's own, not the one shown beside the API key. HitPay signs no
    timestamp, so a captured webhook stays valid: a caller may only use one as a reason to ask HitPay.
    """
    if not salt:
        return False
    expected = hmac.new(salt.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


@dataclass(frozen=True)
class CompletedRequest:
    """The payment request a "completed" event names, and the ids of the payments the event says took money."""

    id: str
    payment_ids: frozenset[str]


def completed_request(raw: bytes) -> CompletedRequest | None:
    """What a "completed" event names, or None for any other event or an unreadable body.

    Only ids come out: whether the request is paid is asked of HitPay, never read from the event.
    """
    try:
        event = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if field(event, "status") != "completed":
        return None
    session_id = field(event, "id")
    if not isinstance(session_id, str):
        return None
    payments = field(event, "payments")
    return CompletedRequest(session_id, payment_ids(money_taken(payments if isinstance(payments, list) else [])))
