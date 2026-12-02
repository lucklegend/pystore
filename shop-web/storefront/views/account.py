"""The account page: who is signed in, and their name. shop-api acts only on the token's user."""
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from ..api import ApiError
from ..decorators import shop_login_required
from ..forms import AccountForm, apply_api_errors
from ..session import refresh_user

THROTTLED_MESSAGE = "Too many changes in a short time. Wait a minute, then save again."


@shop_login_required
def account_details(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        # Read fresh, so a name changed in the CMS since sign-in shows here and in the session.
        account = request.shop_api.me()
        refresh_user(request.session, account)
        form = AccountForm(initial={"full_name": account["full_name"]})
        return render(request, "storefront/account.html", {"form": form, "account": account})

    form = AccountForm(request.POST)
    if form.is_valid():
        try:
            saved = request.shop_api.update_me(form.cleaned_data["full_name"])
        except ApiError as error:
            if error.is_throttled:
                form.add_error(None, THROTTLED_MESSAGE)
            elif error.status == 400:
                apply_api_errors(form, error)
            else:
                raise
        else:
            refresh_user(request.session, saved)
            messages.success(request, "Your name is saved.")
            return redirect("storefront:account")

    # The name is the only field, so every error, non-field ones included, belongs to it.
    form.fields["full_name"].widget.attrs["autofocus"] = True
    return render(request, "storefront/account.html", {"form": form, "account": request.shop_user})
