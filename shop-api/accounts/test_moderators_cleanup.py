from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase

from accounts.test_services import make_superuser
from store.tests.factories import make_user

User = get_user_model()
Membership = User.groups.through


class DropNonStaffModeratorsMigrationTests(TestCase):
    def test_removes_only_users_who_are_not_staff(self):
        migration = import_module("accounts.migrations.0004_drop_non_staff_moderators")
        moderators = Group.objects.get(name="Moderators")
        customer, staff = make_user(), make_user(is_staff=True)
        non_staff_superuser = make_superuser("root", is_staff=False)
        # Written through the through model, which sends no m2m_changed, as the bug left them.
        Membership.objects.filter(group=moderators).delete()
        Membership.objects.bulk_create(
            Membership(user=user, group=moderators) for user in (customer, non_staff_superuser, staff)
        )

        migration.drop_non_staff_from_moderators(apps, schema_editor=None)

        self.assertEqual(list(moderators.user_set.all()), [staff])

    def test_leaves_other_groups_alone(self):
        migration = import_module("accounts.migrations.0004_drop_non_staff_moderators")
        moderators = Group.objects.get(name="Moderators")
        editors = Group.objects.get(name="Editors")
        customer = make_user()
        Membership.objects.bulk_create(
            [Membership(user=customer, group=moderators), Membership(user=customer, group=editors)]
        )

        migration.drop_non_staff_from_moderators(apps, schema_editor=None)

        self.assertEqual(list(customer.groups.all()), [editors])

    def test_does_nothing_without_the_group(self):
        migration = import_module("accounts.migrations.0004_drop_non_staff_moderators")
        Group.objects.filter(name="Moderators").delete()
        make_user()

        migration.drop_non_staff_from_moderators(apps, schema_editor=None)

        self.assertFalse(Group.objects.filter(name="Moderators").exists())
