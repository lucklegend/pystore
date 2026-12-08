"""The /admin/ group page: renaming Moderators shows a field error and saves nothing; other groups still rename."""
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from store.tests.factories import make_user

from .signals import MODERATORS_GROUP, MODERATORS_RENAME_MESSAGE


class AdminGroupTests(TestCase):
    def setUp(self):
        admin = make_user("boss", is_staff=True)
        admin.is_superuser = True
        admin.save()
        self.client.force_login(admin)
        self.moderators, _ = Group.objects.get_or_create(name=MODERATORS_GROUP)
        self.editors, _ = Group.objects.get_or_create(name="Editors")

    def post_rename(self, group: Group, name: str):
        return self.client.post(reverse("admin:auth_group_change", args=[group.pk]), {"name": name})

    def test_renaming_moderators_shows_the_message_and_saves_nothing(self):
        response = self.post_rename(self.moderators, "Moderators.")

        self.assertEqual(response.status_code, 200)  # a 302 would mean it saved, a 500 that only the signal caught it
        self.assertContains(response, escape(MODERATORS_RENAME_MESSAGE))  # the apostrophe is escaped in the page
        self.moderators.refresh_from_db()
        self.assertEqual(self.moderators.name, MODERATORS_GROUP)

    def test_renaming_another_group_still_works(self):
        response = self.post_rename(self.editors, "Editors 2")

        self.assertEqual(response.status_code, 302)
        self.editors.refresh_from_db()
        self.assertEqual(self.editors.name, "Editors 2")

    def test_the_changelist_still_renders(self):
        self.assertEqual(self.client.get(reverse("admin:auth_group_changelist")).status_code, 200)

    def test_the_rename_attack_ends_with_the_customer_outside_moderators(self):
        customer = make_user()

        self.assertEqual(self.post_rename(self.moderators, "Moderators.").status_code, 200)
        customer.groups.add(Group.objects.get(pk=self.moderators.pk))

        self.assertEqual(Group.objects.filter(name="Moderators.").count(), 0)
        self.assertFalse(customer.groups.filter(pk=self.moderators.pk).exists())

    def test_moderators_permissions_can_be_edited_with_the_name_unchanged(self):
        permission = Permission.objects.get(codename="view_group")

        response = self.client.post(
            reverse("admin:auth_group_change", args=[self.moderators.pk]),
            {"name": MODERATORS_GROUP, "permissions": [permission.pk]},
        )

        self.assertEqual(response.status_code, 302)
        self.moderators.refresh_from_db()
        self.assertEqual(self.moderators.name, MODERATORS_GROUP)
        self.assertIn(permission, self.moderators.permissions.all())

    def test_moderators_can_be_deleted(self):
        response = self.client.post(reverse("admin:auth_group_delete", args=[self.moderators.pk]), {"post": "yes"})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Group.objects.filter(name=MODERATORS_GROUP).exists())
