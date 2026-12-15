"""PayMongo's webhook, kept apart from the shop's API views: it has no user, only a signature."""
import time

from django.conf import settings
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .payments import PaymentUnavailable, confirm_session, get_gateway
from .paymongo import SIGNATURE_HEADER, paid_session_id, verify_signature


class PayMongoWebhookView(APIView):
    """PayMongo's notice that something happened to a checkout session.

    The signature alone authenticates it. A verified "paid" event only names a session, which is then
    checked with PayMongo exactly as the storefront's return check does; the status in the payload is
    never used. Any other verified event, and one for a session that isn't ours, gets a 200 so PayMongo
    stops sending it. A check that fails is a 503, which PayMongo retries. Replaying a verified event
    within the time window only repeats that check, so it can change nothing.
    """

    # No authentication class, so no session, cookie or CSRF token is read or needed. Throttled per IP.
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "payment_webhook"

    def post(self, request: Request) -> Response:
        # The bytes PayMongo signed, taken before anything parses them.
        raw = request.body
        gateway = get_gateway()
        if gateway is None:
            raise PaymentUnavailable()
        signature = request.headers.get(SIGNATURE_HEADER, "")
        secret = settings.PAYMONGO_WEBHOOK_SECRET
        if not verify_signature(raw, signature, secret, live=gateway.live, now=time.time()):
            return Response({"detail": "Invalid signature."}, status=status.HTTP_400_BAD_REQUEST)
        session_id = paid_session_id(raw)
        if session_id is not None:
            confirm_session(session_id, gateway)
        return Response(status=status.HTTP_200_OK)
