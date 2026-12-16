"""Access checks for storefront views.

These only shape the UI; shop-api enforces the real permissions on every call.
"""
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse


def login_redirect(request: HttpRequest, next_url: str, message: str) -> HttpResponse:
    """Flash message, then send the shopper to log in and on to next_url."""
    messages.info(request, message)
    query = urlencode({"next": next_url})
    return redirect(f"{reverse('storefront:login')}?{query}")


def shop_login_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.shop_user:
            return login_redirect(request, request.get_full_path(), "Please log in to continue.")
        return view(request, *args, **kwargs)

    return wrapper


def shop_staff_required(view):
    @shop_login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.shop_user.get("is_staff"):
            raise PermissionDenied("Staff only.")
        return view(request, *args, **kwargs)

    return wrapper
