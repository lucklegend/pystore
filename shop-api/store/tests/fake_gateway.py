"""A stand-in for the PayMongo gateway. Nothing here reaches the network.

It keeps each session's state in memory, so a test can have it paid, expired, or unreachable, and can
run code at the moment a session is being created or expired to stage a race.
"""
from collections.abc import Callable
from dataclasses import replace
from itertools import count

from django.db import connection

from store.paymongo import Checkout, GatewayError, SessionState


class FakeGateway:
    def __init__(self, *, live: bool = False, provider: str = "paymongo") -> None:
        self.provider = provider
        self.live = live
        self.calls: list[tuple[str, str]] = []
        self.checkouts: list[Checkout] = []
        self.sessions: dict[str, SessionState] = {}
        # Session ids whose retrieve (or expire) raises GatewayError, and whether create does.
        self.unreachable: set[str] = set()
        self.cannot_expire: set[str] = set()
        self.create_fails = False
        # Runs in the middle of create_session, as another request would.
        self.during_create: Callable[[], None] | None = None
        # Runs once, after expire_session has expired a session and before it answers, as another request
        # would while the expire is on the wire. Cleared before it runs, so later expires don't run it again.
        self.during_expire: Callable[[], None] | None = None
        # Whether each call was made inside a database transaction.
        self.in_transaction: list[bool] = []
        self._ids = count(1)

    def called(self, name: str) -> list[str]:
        return [argument for call, argument in self.calls if call == name]

    def add(self, session_id: str, status: str = "open", **fields) -> SessionState:
        state = SessionState(
            id=session_id,
            checkout_url=f"https://checkout.example/{session_id}",
            status=status,
            method=fields.get("method", ""),
            payment_id=fields.get("payment_id", ""),
        )
        self.sessions[session_id] = state
        return state

    def pay(self, session_id: str, method: str = "gcash") -> None:
        self.sessions[session_id] = replace(
            self.sessions[session_id], status="paid", method=method, payment_id=f"pay_{session_id}"
        )

    def record(self, call: str, argument: str) -> None:
        self.calls.append((call, argument))
        self.in_transaction.append(connection.in_atomic_block)

    def create_session(self, checkout: Checkout) -> SessionState:
        self.record("create", checkout.reference)
        self.checkouts.append(checkout)
        if self.create_fails:
            raise GatewayError("create is down")
        if self.during_create is not None:
            self.during_create()
        return self.add(f"cs_new{next(self._ids)}")

    def retrieve_session(self, session_id: str) -> SessionState:
        self.record("retrieve", session_id)
        if session_id in self.unreachable:
            raise GatewayError(f"{session_id} is unreachable")
        return self.sessions[session_id]

    def expire_session(self, session_id: str) -> SessionState:
        self.record("expire", session_id)
        if session_id in self.unreachable or session_id in self.cannot_expire:
            raise GatewayError(f"{session_id} can't be expired")
        current = self.sessions[session_id]
        if current.status == "paid":
            raise GatewayError("a paid session can't be expired")
        expired = replace(current, status="expired")
        self.sessions[session_id] = expired
        if self.during_expire is not None:
            meanwhile, self.during_expire = self.during_expire, None
            meanwhile()
        return expired
