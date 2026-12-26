import re

from django.views.debug import SafeExceptionReporterFilter


class ShopExceptionReporterFilter(SafeExceptionReporterFilter):
    """Django's filter, which also masks names holding SALT: in the settings, and in the environment beside them."""

    hidden_settings = re.compile(f"{SafeExceptionReporterFilter.hidden_settings.pattern}|SALT", flags=re.IGNORECASE)
