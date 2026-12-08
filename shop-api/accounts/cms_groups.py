"""The CMS group pages (/cms/groups/), with a group form that refuses renaming Moderators (ticket 0005).

Wagtail takes its group views from WagtailUsersAppConfig.group_viewset and its form from
GroupViewSet.get_form_class, so both are subclassed here; the rule itself is signals.refuse_moderators_rename.
"""
from django.contrib.auth.models import Group
from django.db import router
from wagtail.users.forms import GroupForm
from wagtail.users.views.groups import GroupViewSet

from .signals import refuse_moderators_rename


class ShopGroupForm(GroupForm):
    def clean_name(self) -> str:
        name = super().clean_name()
        # The pre_save guard refuses the rename anyway, as a 500. Raising here puts the reason under Name instead.
        refuse_moderators_rename(self.instance.pk, name, router.db_for_write(Group, instance=self.instance))
        return name


class ShopGroupViewSet(GroupViewSet):
    def get_form_class(self, for_update: bool = False) -> type[GroupForm]:
        return ShopGroupForm
