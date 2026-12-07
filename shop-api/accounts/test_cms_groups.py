"""The CMS group pages: renaming Moderators is refused with a field error, and other groups rename as before."""
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from .apps import AccountsConfig
from .cms_groups import ShopGroupForm
from store.tests.factories import make_user

from .signals import MODERATORS_GROUP, MODERATORS_RENAME_MESSAGE


class CmsGroupEditTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("root", "root@example.com", "x"))
        self.moderators = Group.objects.get(name=MODERATORS_GROUP)
        self.url = reverse("wagtailusers_groups:edit", args=[self.moderators.pk])

    def test_the_edit_page_uses_the_shop_group_form(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["form"], ShopGroupForm)

    def test_renaming_moderators_shows_the_reason_and_saves_nothing(self):
        # The permission panels' formsets are left out: the view stops at the invalid main form.
        response = self.client.post(self.url, {"name": "Moderators."})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, escape(MODERATORS_RENAME_MESSAGE))  # the page escapes the apostrophe
        self.assertFormError(response.context["form"], "name", MODERATORS_RENAME_MESSAGE)
        self.moderators.refresh_from_db()
        self.assertEqual(self.moderators.name, MODERATORS_GROUP)

    def valid_post(self, response, **fields) -> dict:
        # A full edit POST: the main form's fields plus every permission panel's management form (no panel rows).
        data = {"name": MODERATORS_GROUP, **fields}
        for panel in response.context["permission_panels"]:
            management = panel.management_form
            data.update({management.add_prefix("TOTAL_FORMS"): 0, management.add_prefix("INITIAL_FORMS"): 0})
        return data

    def test_the_rename_attack_ends_with_the_customer_outside_moderators(self):
        customer = make_user()

        response = self.client.post(self.url, {"name": "Moderators."})
        self.assertEqual(response.status_code, 200)
        customer.groups.add(Group.objects.get(pk=self.moderators.pk))

        self.assertEqual(Group.objects.filter(name="Moderators.").count(), 0)
        self.assertFalse(customer.groups.filter(pk=self.moderators.pk).exists())

    def test_moderators_permissions_can_be_edited_with_the_name_unchanged(self):
        get_response = self.client.get(self.url)
        # Wagtail offers only some permissions in this form: pick one it offers and Moderators lacks.
        permission = get_response.context["form"].fields["permissions"].queryset.exclude(
            pk__in=self.moderators.permissions.all()
        ).first()
        data = self.valid_post(get_response, permissions=[permission.pk])

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 302)
        self.moderators.refresh_from_db()
        self.assertEqual(self.moderators.name, MODERATORS_GROUP)
        self.assertIn(permission, self.moderators.permissions.all())

    def test_moderators_can_be_deleted(self):
        response = self.client.post(reverse("wagtailusers_groups:delete", args=[self.moderators.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Group.objects.filter(name=MODERATORS_GROUP).exists())


class ShopGroupFormTests(TestCase):
    def test_another_group_can_be_renamed(self):
        form = ShopGroupForm(data={"name": "Editors 2"}, instance=Group.objects.get(name="Editors"))

        self.assertTrue(form.is_valid(), form.errors)

    def test_moderators_cannot_be_renamed(self):
        form = ShopGroupForm(data={"name": "Moderators."}, instance=Group.objects.get(name=MODERATORS_GROUP))

        self.assertFalse(form.is_valid())
        self.assertTrue(form.has_error("name", code="moderators_rename"))

    def test_a_new_group_can_take_a_name_like_moderators(self):
        form = ShopGroupForm(data={"name": "Moderators."})

        self.assertTrue(form.is_valid(), form.errors)


class AppConfigTests(TestCase):
    def test_accounts_keeps_its_own_app_config(self):
        # A second AppConfig in accounts/apps.py would replace it with a bare one, and no accounts signal would connect.
        self.assertIsInstance(apps.get_app_config("accounts"), AccountsConfig)
