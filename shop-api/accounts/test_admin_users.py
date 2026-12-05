"""The /admin/ user pages: demoting a user takes Moderators with them, and nothing else about a save is over-removed."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from config.fixture_secrets import USER_PASSWORD
from store.tests.factories import make_user

from .signals import MODERATORS_GROUP


class AdminUserTests(TestCase):
    def setUp(self):
        self.admin = make_user("boss", is_staff=True)
        self.admin.is_superuser = True
        self.admin.save()
        self.client.force_login(self.admin)
        self.moderators, _ = Group.objects.get_or_create(name=MODERATORS_GROUP)
        self.editors, _ = Group.objects.get_or_create(name="Editors")

    def group_names(self, user) -> set[str]:
        return set(user.groups.values_list("name", flat=True))

    def post_change(self, user, *, is_staff: bool, groups: list[Group]):
        """Post the change form as the page renders it. An unticked box is left out of the post."""
        data = {
            "username": user.username,
            "email": user.email,
            "first_name": "",
            "last_name": "",
            "is_active": "on",
            "date_joined_0": user.date_joined.strftime("%Y-%m-%d"),
            "date_joined_1": user.date_joined.strftime("%H:%M:%S"),
            "last_login_0": "",
            "last_login_1": "",
            "groups": [group.pk for group in groups],
        }
        if is_staff:
            data["is_staff"] = "on"
        return self.client.post(reverse("admin:auth_user_change", args=[user.pk]), data)

    def test_demoting_a_moderator_with_the_moderators_box_still_ticked_removes_moderators(self):
        user = make_user("demoted", is_staff=True)
        user.groups.add(self.editors)
        self.assertEqual(self.group_names(user), {"Editors", MODERATORS_GROUP})

        response = self.post_change(user, is_staff=False, groups=[self.moderators, self.editors])

        self.assertEqual(response.status_code, 302)  # a form error would be a 200 and save nothing
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertEqual(self.group_names(user), {"Editors"})

    def test_saving_a_staff_user_unchanged_keeps_their_groups(self):
        user = make_user("steady", is_staff=True)
        user.groups.add(self.editors)

        response = self.post_change(user, is_staff=True, groups=[self.moderators, self.editors])

        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.is_staff)
        self.assertEqual(self.group_names(user), {"Editors", MODERATORS_GROUP})

    def test_ticking_moderators_on_a_customer_does_not_stick(self):
        customer = make_user("customer")

        response = self.post_change(customer, is_staff=False, groups=[self.moderators])

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.group_names(customer), set())

    def test_adding_a_user_creates_a_customer_with_no_groups(self):
        response = self.client.post(
            reverse("admin:auth_user_add"),
            {"username": "newbie", "password1": USER_PASSWORD, "password2": USER_PASSWORD, "usable_password": "true"},
        )

        self.assertEqual(response.status_code, 302)
        created = get_user_model().objects.get(username="newbie")
        self.assertFalse(created.is_staff)
        self.assertEqual(self.group_names(created), set())
