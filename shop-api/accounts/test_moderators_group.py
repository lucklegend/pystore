"""The Moderators group can't be renamed through the ORM: the staff-only rule finds it by name, so a rename switches it off."""
import json

from django.contrib.auth.models import Group
from django.core import serializers
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase

from store.tests.factories import make_user

from .signals import MODERATORS_GROUP


class ModeratorsRenameGuardTests(TestCase):
    def setUp(self):
        self.moderators = Group.objects.get(name=MODERATORS_GROUP)

    def is_moderator(self, user) -> bool:
        return user.groups.filter(pk=self.moderators.pk).exists()

    def assert_rename_refused(self, save) -> None:
        # The refusal is raised inside the save; the atomic block keeps the test's own transaction usable afterwards.
        with self.assertRaises(ValidationError) as caught, transaction.atomic():
            save()
        self.assertEqual(caught.exception.code, "moderators_rename")

    def assert_name_kept(self) -> None:
        self.moderators.refresh_from_db()
        self.assertEqual(self.moderators.name, MODERATORS_GROUP)

    def test_rename_is_refused_and_a_customer_ticked_in_stays_out(self):
        customer = make_user()
        self.moderators.name = "Moderators."

        self.assert_rename_refused(self.moderators.save)

        self.assert_name_kept()
        customer.groups.add(self.moderators)
        self.assertFalse(self.is_moderator(customer))

    def test_rename_through_update_fields_is_refused(self):
        self.moderators.name = "Moderators."

        self.assert_rename_refused(lambda: self.moderators.save(update_fields=["name"]))

        self.assert_name_kept()

    def test_rename_through_an_explicit_pk_is_refused(self):
        # Adding in memory, but the save is still an UPDATE of the stored Moderators row.
        self.assert_rename_refused(Group(pk=self.moderators.pk, name="Moderators.").save)

        self.assert_name_kept()

    def test_saving_with_the_name_unchanged_still_works(self):
        self.moderators.save()
        self.moderators.save(update_fields=["name"])

        self.assert_name_kept()

    def test_another_group_can_be_renamed(self):
        editors = Group.objects.get(name="Editors")

        editors.name = "Editors 2"
        editors.save()

        editors.refresh_from_db()
        self.assertEqual(editors.name, "Editors 2")

    def test_a_new_group_named_like_moderators_does_not_hide_the_restricted_one(self):
        Group.objects.create(name="Moderators 2")
        self.moderators.name = "Moderators 2"

        # The name is taken, but the guard must refuse before the unique constraint does.
        self.assert_rename_refused(self.moderators.save)

        self.assert_name_kept()

    def test_a_deleted_moderators_can_be_recreated_and_the_new_group_is_protected(self):
        self.moderators.delete()

        recreated = Group.objects.create(name=MODERATORS_GROUP)

        recreated.name = "Moderators."
        self.assert_rename_refused(recreated.save)
        recreated.refresh_from_db()
        self.assertEqual(recreated.name, MODERATORS_GROUP)

    def test_a_group_renamed_to_moderators_after_the_original_is_deleted_is_protected(self):
        self.moderators.delete()
        editors = Group.objects.get(name="Editors")

        editors.name = MODERATORS_GROUP
        editors.save()

        editors.name = "Editors"
        self.assert_rename_refused(editors.save)
        editors.refresh_from_db()
        self.assertEqual(editors.name, MODERATORS_GROUP)

    def test_a_fixture_that_renames_moderators_is_refused(self):
        fixture = json.dumps(
            [{"model": "auth.group", "pk": self.moderators.pk, "fields": {"name": "Moderators.", "permissions": []}}]
        )
        (deserialized,) = serializers.deserialize("json", fixture)

        self.assert_rename_refused(deserialized.save)

        self.assert_name_kept()
