"""Spacing out the calls to a payment provider that limits how many the shop may make."""
import time
from collections.abc import Callable

from .gateway import Gateway
from .paymongo import Checkout, SessionState


class PacedGateway:
    """A gateway whose calls start at least `interval` seconds apart. It sleeps, so only a job may use one.

    Never call it under a database lock. A call that fails counts too, since the provider still received it.
    """

    def __init__(
        self,
        gateway: Gateway,
        interval: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.gateway = gateway
        self.provider = gateway.provider
        self.live = gateway.live
        self.interval = interval
        self.clock = clock
        self.sleep = sleep
        # The clock reading before which no call may start, or None before the first one.
        self.next_start: float | None = None

    def create_session(self, checkout: Checkout) -> SessionState:
        self.wait()
        return self.gateway.create_session(checkout)

    def retrieve_session(self, session_id: str) -> SessionState:
        self.wait()
        return self.gateway.retrieve_session(session_id)

    def expire_session(self, session_id: str) -> SessionState:
        self.wait()
        return self.gateway.expire_session(session_id)

    def wait(self) -> None:
        if self.next_start is not None:
            left = self.next_start - self.clock()
            if left > 0:
                self.sleep(left)
        self.next_start = self.clock() + self.interval
