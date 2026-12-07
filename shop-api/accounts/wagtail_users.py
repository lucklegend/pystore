"""Wagtail's users app with the shop's group views, listed in INSTALLED_APPS in place of "wagtail.users".

This is not in accounts/apps.py: a second AppConfig there, with none marked default, would make Django use a
bare AppConfig for accounts, and AccountsConfig.ready() would stop connecting the accounts signals.
App configs load before models, so this module imports nothing else.
"""
from wagtail.users.apps import WagtailUsersAppConfig


class ShopWagtailUsersConfig(WagtailUsersAppConfig):
    group_viewset = "accounts.cms_groups.ShopGroupViewSet"
