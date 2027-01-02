"""Spacing out the calls to a payment provider that limits how many the shop may make."""
import time
from collections.abc import Callable

from .gateway import Gateway
from .paymongo import Checkout, SessionState, SessionUnclear


class PacedGateway:
    """A gateway whose calls start at least `interval` seconds apart. It sleeps, so only a job may use one.

    Ending the session it has just asked about is the exception: that doesn't wait, and the next call waits for both.
    The answer says whether a payment is in progress, and one could start during a wait and be missed.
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
        # The session the last call got an answer about, or None if that call did anything else.
        self.just_asked: str | None = None

    def create_session(self, checkout: Checkout) -> SessionState:
        self.wait()
        return self.gateway.create_session(checkout)

    def retrieve_session(self, session_id: str) -> SessionState:
        self.wait()
        try:
            state = self.gateway.retrieve_session(session_id)
        except SessionUnclear:
            # An answer too: the caller may end the session if staff have dealt with the money it holds.
            self.just_asked = session_id
            raise
        self.just_asked = session_id
        return state

    def expire_session(self, session_id: str) -> SessionState:
        if self.just_asked == session_id:
            self.skip_wait()
        else:
            self.wait()
        return self.gateway.expire_session(session_id)

    def wait(self) -> None:
        self.just_asked = None
        left = self.time_left()
        if left > 0:
            self.sleep(left)
        self.next_start = self.clock() + self.interval

    def skip_wait(self) -> None:
        """Start a call now, and add the wait it skips to the next one's."""
        self.just_asked = None
        self.next_start = self.clock() + self.time_left() + self.interval

    def time_left(self) -> float:
        return 0 if self.next_start is None else max(0, self.next_start - self.clock())
