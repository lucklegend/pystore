"""PayMongo's Checkout Sessions API and its webhook signatures.

Every PayMongo-specific URL, field name, header and status value lives in this module, so a correction
touches only this file. Callers get a SessionState in the shop's own words, and no PayMongo JSON.

UNVERIFIED: the PayMongo facts here were written from memory, not from PayMongo's docs. Each one is
marked "Unverified" where it is used, and must be checked against the docs before live keys go in.
"""
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote

import requests

# Unverified: PayMongo's smallest checkout amount, in PHP.
MINIMUM_AMOUNT = Decimal("20.00")
# Unverified: the names PayMongo gives card, GCash and Maya, both when asked for them and when one has paid.
PAYMENT_METHODS = ("card", "gcash", "paymaya")
# Unverified: the webhook's signature header and the event sent when a checkout session is paid.
SIGNATURE_HEADER = "Paymongo-Signature"
PAID_EVENT = "checkout_session.payment.paid"
# A signed webhook older or newer than this is refused, so a captured one can't be replayed for long.
SIGNATURE_TOLERANCE_SECONDS = 5 * 60
# shop-web gives up on shop-api after its 5-second SHOP_API_TIMEOUT. A client given this as its budget spends
# at most this long on all its calls together, however many a request makes, so a slow PayMongo becomes our
# 503 rather than shop-web's timeout. A client without a budget gives each call this long.
TIMEOUT_SECONDS = 4
# Under a budget, the most of what is left that connecting may take.
CONNECT_SECONDS = 1.0

# "failed" is a refused attempt on a page that may take another: not payable for certain, nor ended for certain.
# PayMongo's sessions are never reported so.
SessionStatus = Literal["open", "paid", "expired", "failed"]


@dataclass(frozen=True)
class LineItem:
    name: str
    quantity: int
    # The unit price, in the currency's main unit (pesos, not centavos).
    amount: Decimal


@dataclass(frozen=True)
class Checkout:
    """What to ask PayMongo to collect, and where to send the shopper afterwards."""

    reference: str
    description: str
    currency: str
    line_items: tuple[LineItem, ...]
    success_url: str
    cancel_url: str


@dataclass(frozen=True)
class SessionState:
    """A checkout session as PayMongo reports it."""

    id: str
    checkout_url: str
    status: SessionStatus
    # One of PAYMENT_METHODS once paid, else "". Also "" if PayMongo names a method we don't offer.
    method: str
    # PayMongo's id for the payment once paid, else "".
    payment_id: str
    # The money taken, once paid, and the order it was asked for. Only HitPay's are read: left as they are here,
    # they mean "not reported".
    amount: Decimal | None = None
    currency: str = ""
    reference: str = ""
    # A payment on it has been started and may still take money, whatever its status. Only HitPay reports this.
    in_progress: bool = False


class GatewayError(Exception):
    """PayMongo couldn't be reached, refused the request, or answered with something unreadable."""


class NoAnswer(GatewayError):
    """The call got no answer, so it may have gone through. Only HitPay's client raises this."""


class SessionGone(GatewayError):
    """The provider has no such session, so it can't say whether it was paid. Only HitPay's client raises this."""


class SessionUnclear(GatewayError):
    """The session holds money, or may, but isn't one payment in full. Asking again won't settle it, so staff must.

    Only HitPay's client raises this. `payment_ids` names the payments that took the money, and `state` is what the
    session counts as once staff have dealt with them.
    """

    def __init__(self, message: str, *, payment_ids: frozenset[str], state: SessionState) -> None:
        super().__init__(message)
        self.payment_ids = payment_ids
        self.state = state


def is_live_key(secret_key: str) -> bool:
    # config.settings calls this at startup, so this module must not import Django.
    # Unverified: live secret keys start sk_live_, test ones sk_test_.
    return secret_key.startswith("sk_live_")


class PayMongoClient:
    """Checkout Sessions, called with the secret key. The HTTP session is passed in, so tests can fake it."""

    # Payment.Provider.PAYMONGO's value, spelled out since this module must not import Django.
    provider = "paymongo"

    def __init__(
        self,
        secret_key: str,
        base_url: str,
        http: requests.Session,
        *,
        budget: float | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http
        # Unverified: HTTP Basic auth, the secret key as the username and an empty password.
        self.auth = (secret_key, "")
        # The webhook signature to check follows the key's mode.
        self.live = is_live_key(secret_key)
        self.clock = clock
        # The clock reading at which the budget runs out, or None for no budget.
        self.deadline = None if budget is None else clock() + budget

    def create_session(self, checkout: Checkout) -> SessionState:
        # Unverified: the endpoint and every attribute name, and amounts as integer centavos.
        attributes = {
            "line_items": [
                {
                    "name": item.name,
                    "quantity": item.quantity,
                    "amount": centavos(item.amount),
                    "currency": checkout.currency,
                }
                for item in checkout.line_items
            ],
            "payment_method_types": list(PAYMENT_METHODS),
            "success_url": checkout.success_url,
            "cancel_url": checkout.cancel_url,
            "reference_number": checkout.reference,
            "description": checkout.description,
            # PayMongo emails the receipt; the shop sends none of its own.
            "send_email_receipt": True,
            "show_line_items": True,
            "metadata": {"reference": checkout.reference},
        }
        return self.call("POST", "/checkout_sessions", {"data": {"attributes": attributes}})

    def retrieve_session(self, session_id: str) -> SessionState:
        # Unverified: the endpoint.
        return self.call("GET", f"/checkout_sessions/{quote(session_id, safe='')}")

    def expire_session(self, session_id: str) -> SessionState:
        # Unverified: the endpoint, and that it answers with the session as it now stands.
        return self.call("POST", f"/checkout_sessions/{quote(session_id, safe='')}/expire")

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> SessionState:
        timeout = self.timeout(f"{method} {path}")
        try:
            response = self.http.request(method, self.base_url + path, json=body, auth=self.auth, timeout=timeout)
        except requests.RequestException as error:
            raise GatewayError(f"{method} {path}: {error}") from error
        if not response.ok:
            # PayMongo's error body names the field it refused, which the works-check needs to see.
            raise GatewayError(f"{method} {path}: HTTP {response.status_code} {response.text[:500]}")
        try:
            data = response.json()
        except ValueError as error:
            raise GatewayError(f"{method} {path}: the answer isn't JSON") from error
        return parse_session(data)

    def timeout(self, what: str) -> float | tuple[float, float]:
        """The next call's timeout: TIMEOUT_SECONDS, or under a budget what is left of it.

        requests times connecting and waiting for the answer separately, so under a budget the two share
        what is left, and a call answered in one piece ends within it. Connecting takes milliseconds while
        PayMongo sends nothing until its work is done, so connecting gets a short share and the answer the rest.
        """
        if self.deadline is None:
            return TIMEOUT_SECONDS
        left = self.deadline - self.clock()
        if left <= 0:
            raise GatewayError(f"{what}: no time left for this request")
        connect = min(CONNECT_SECONDS, left / 2)
        return (connect, left - connect)


def centavos(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value())


def field(value: object, key: str) -> object:
    """value[key] when value is a JSON object, else None, so a missing level anywhere reads as None."""
    return value.get(key) if isinstance(value, dict) else None


def parse_session(body: object) -> SessionState:
    """Read a checkout session resource.

    Unverified: data.id, data.attributes.checkout_url and .status ("expired"), .payments[] with
    attributes.status "paid" and attributes.source.type, and .payment_intent.attributes.status "succeeded".
    """
    data = field(body, "data")
    attributes = field(data, "attributes")
    session_id = field(data, "id")
    checkout_url = field(attributes, "checkout_url")
    if not isinstance(session_id, str) or not isinstance(checkout_url, str):
        raise GatewayError("The checkout session has no id or checkout_url.")

    payments = field(attributes, "payments")
    paid_payment = next(
        (
            payment
            for payment in (payments if isinstance(payments, list) else [])
            if field(field(payment, "attributes"), "status") == "paid"
        ),
        None,
    )
    intent_status = field(field(field(attributes, "payment_intent"), "attributes"), "status")
    if paid_payment is None and intent_status != "succeeded":
        status: SessionStatus = "expired" if field(attributes, "status") == "expired" else "open"
        return SessionState(session_id, checkout_url, status, method="", payment_id="")

    source_type = field(field(field(paid_payment, "attributes"), "source"), "type")
    payment_id = field(paid_payment, "id")
    return SessionState(
        session_id,
        checkout_url,
        "paid",
        method=source_type if isinstance(source_type, str) and source_type in PAYMENT_METHODS else "",
        payment_id=payment_id if isinstance(payment_id, str) else "",
    )


def verify_signature(raw: bytes, header: str, secret: str, *, live: bool, now: float) -> bool:
    """True when `header` signs the raw request body with the webhook secret, within the tolerance of `now`.

    Unverified: the header reads "t=<unix seconds>,te=<hex>,li=<hex>", with te signed in test mode and
    li in live mode, each an HMAC-SHA256 in hex over "<t>.<raw body>".
    """
    if not secret:
        return False
    parts = {}
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        parts[key] = value
    timestamp = parts.get("t", "")
    signature = parts.get("li" if live else "te", "")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp) or not signature:
        return False
    if abs(now - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def paid_session_id(raw: bytes) -> str | None:
    """The checkout session a "paid" event names, or None for any other event or an unreadable body.

    Only an id comes out: whether the session is paid is asked of PayMongo, never read from the event.
    Unverified: the event's data.attributes.type, and the session at data.attributes.data.id.
    """
    try:
        event = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    attributes = field(field(event, "data"), "attributes")
    if field(attributes, "type") != PAID_EVENT:
        return None
    session_id = field(field(attributes, "data"), "id")
    return session_id if isinstance(session_id, str) else None
