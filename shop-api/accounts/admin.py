"""The /admin/ group page: renaming Moderators is refused as a field error rather than a 500 (ticket 0005)."""
from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin
from django.contrib.auth.models import Group
from django.db import router

from .signals import refuse_moderators_rename


class GroupForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = ("name", "permissions")

    def clean_name(self) -> str:
        name = self.cleaned_data["name"]
        refuse_moderators_rename(self.instance.pk, name, router.db_for_write(Group, instance=self.instance))
        return name


# django.contrib.auth precedes accounts in INSTALLED_APPS, so the stock registration exists to replace.
admin.site.unregister(Group)
admin.site.register(Group, GroupAdmin, form=GroupForm)
