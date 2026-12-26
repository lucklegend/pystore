"""The payment providers' webhooks, kept apart from the shop's API views: they have no user, only a signature."""
import time

from django.conf import settings
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import hitpay
from .hitpay_events import confirm_completed
from .models import Payment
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
        gateway = get_gateway(Payment.Provider.PAYMONGO)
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


class HitPayWebhookView(APIView):
    """HitPay's notice that something happened to a payment request.

    The signature alone authenticates it, and it covers only the body, so the event's headers are never read. A
    verified "completed" event only names a request, which is then checked with HitPay. If HitPay can't confirm it,
    the payment is flagged for staff: money paid to a deleted request is reported nowhere else. Any other verified
    event, and one for a request that isn't ours, gets a 200. A check that asking again could settle is a 503.
    HitPay signs no timestamp, so an event can be replayed forever: it can only repeat the check, since the same
    payments never flag it twice.
    """

    # As PayMongoWebhookView's, including the one throttle allowance per IP.
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "payment_webhook"

    def post(self, request: Request) -> Response:
        # The bytes HitPay signed, taken before anything parses them.
        raw = request.body
        gateway = get_gateway(Payment.Provider.HITPAY)
        if gateway is None:
            raise PaymentUnavailable()
        signature = request.headers.get(hitpay.SIGNATURE_HEADER, "")
        if not hitpay.verify_signature(raw, signature, settings.HITPAY_SALT):
            return Response({"detail": "Invalid signature."}, status=status.HTTP_400_BAD_REQUEST)
        completed = hitpay.completed_request(raw)
        if completed is not None:
            confirm_completed(completed, gateway)
        return Response(status=status.HTTP_200_OK)
