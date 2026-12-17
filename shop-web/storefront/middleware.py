from __future__ import annotations

from typing import Callable

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from .api import ApiError, ShopApi
from .decorators import login_redirect
from .session import current_token, current_user, sign_out


class ShopApiMiddleware:
    """Attach API clients and the logged-in shop user to every request,
    and turn API failures that views don't handle into sensible responses.

    `request.public_api` sends no token, for public content such as CMS pages and navigation:
    shop-api answers a revoked token with 401 even where no sign-in is needed, which would
    otherwise empty the menu and send the visitor of a public page to the login form.
    `request.shop_api` acts as the logged-in user.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.public_api = ShopApi(settings.SHOP_API_URL, token=None, timeout=settings.SHOP_API_TIMEOUT)
        request.shop_api = ShopApi(
            settings.SHOP_API_URL,
            token=current_token(request.session),
            timeout=settings.SHOP_API_TIMEOUT,
        )
        request.shop_user = current_user(request.session)
        return self.get_response(request)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if not isinstance(exception, ApiError):
            return None
        if exception.status == 401:
            sign_out(request.session)
            return login_redirect(request, request.get_full_path(), "Your session has expired. Please log in again.")
        if exception.status == 404:
            raise Http404(exception.message)
        status = exception.status if exception.status in (403, 503) else 502
        return render(request, "storefront/api_error.html", {"error": exception}, status=status)
