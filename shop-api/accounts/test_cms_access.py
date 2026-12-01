"""Who may use the CMS and Django admin, and how fast a change to that is felt, through the real URLconf."""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from rest_framework.authtoken.models import Token

from accounts.models import LoginSession
from accounts.services import sign_out_everywhere
from store.tests.factories import make_user

User = get_user_model()
LOGIN_REDIRECT = "/cms/login/"


def is_login_redirect(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(LOGIN_REDIRECT)


def make_superuser(*, is_staff: bool = True):
    user = User.objects.create_superuser("root", "root@example.com", "x")
    if not is_staff:
        User.objects.filter(pk=user.pk).update(is_staff=False)
        user.refresh_from_db()
    return user


class AdminAreasTests(TestCase):
    """A staff editor works on content; user and group administration is the superuser's."""

    def test_the_superuser_reaches_users_and_groups(self):
        self.client.force_login(make_superuser())

        for path in ("/cms/users/", "/cms/groups/"):
            with self.subTest(path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_a_staff_editor_is_refused_users_and_groups(self):
        self.client.force_login(make_user(is_staff=True))

        for path in ("/cms/users/", "/cms/groups/"):
            with self.subTest(path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, 302)
                self.assertFalse(response["Location"].startswith(LOGIN_REDIRECT))  # refused, not signed out

    def test_a_staff_editor_reaches_pages_images_and_documents(self):
        self.client.force_login(make_user(is_staff=True))

        for path in ("/cms/pages/", "/cms/images/", "/cms/documents/"):
            with self.subTest(path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_a_staff_editor_sees_only_the_image_and_document_models_in_django_admin(self):
        self.client.force_login(make_user(is_staff=True))

        response = self.client.get("/admin/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/admin/wagtailimages/image/")
        self.assertContains(response, "/admin/wagtaildocs/document/")
        for hidden in ("/admin/auth/user/", "/admin/auth/group/", "/admin/store/order/", "/admin/store/product/"):
            with self.subTest(hidden):
                self.assertNotContains(response, hidden)

    def test_the_superuser_sees_every_model_in_django_admin(self):
        self.client.force_login(make_superuser())

        response = self.client.get("/admin/")

        for shown in ("/admin/auth/user/", "/admin/store/order/", "/admin/wagtailimages/image/"):
            with self.subTest(shown):
                self.assertContains(response, shown)

    def test_a_customer_gets_neither_area(self):
        self.client.force_login(make_user())

        self.assertTrue(is_login_redirect(self.client.get("/cms/")))
        admin = self.client.get("/admin/")
        self.assertEqual(admin.status_code, 302)
        self.assertTrue(admin["Location"].startswith("/admin/login/"))


class RevocationTests(TestCase):
    """A change in the database is felt on the very next request, with no sign-in in between."""

    def test_removing_superuser_from_a_superuser_who_is_not_staff_ends_the_session(self):
        superuser = make_superuser(is_staff=False)
        self.client.force_login(superuser)
        self.assertEqual(self.client.get("/cms/users/").status_code, 200)

        User.objects.filter(pk=superuser.pk).update(is_superuser=False)

        self.assertTrue(is_login_redirect(self.client.get("/cms/users/")))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(is_login_redirect(self.client.get("/cms/")))

    def test_removing_superuser_from_a_staff_superuser_keeps_the_dashboard_and_loses_user_admin(self):
        superuser = make_superuser()
        self.client.force_login(superuser)
        self.assertEqual(self.client.get("/cms/users/").status_code, 200)

        superuser.is_superuser = False
        superuser.save()  # a staff user who is not a superuser joins Moderators, as when an admin edits the user

        self.assertEqual(self.client.get("/cms/").status_code, 200)
        users = self.client.get("/cms/users/")
        self.assertEqual(users.status_code, 302)
        self.assertFalse(users["Location"].startswith(LOGIN_REDIRECT))

    def test_deactivating_a_staff_user_is_refused_on_every_cms_route(self):
        staff = make_user(is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/cms/pages/").status_code, 200)

        User.objects.filter(pk=staff.pk).update(is_active=False)

        for path in ("/cms/", "/cms/pages/", "/cms/images/"):
            with self.subTest(path):
                self.assertTrue(is_login_redirect(self.client.get(path)))

    def test_a_former_staff_user_cannot_sign_in_with_the_password_form(self):
        former = make_user(is_staff=False)

        response = self.client.post("/cms/login/", {"username": former.username, "password": "irrelevant"})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(is_login_redirect(self.client.get("/cms/")))


class SignOutEverywhereTests(TestCase):
    """The same user signed in in two browsers: signing out of one ends both, and the API token."""

    def test_logging_out_of_the_cms_in_one_browser_ends_the_other_browsers_session(self):
        staff = make_user(is_staff=True)
        token = Token.objects.create(user=staff)
        first, second = Client(), Client()
        first.force_login(staff)
        second.force_login(staff)
        self.assertEqual(second.get("/cms/").status_code, 200)

        response = first.post("/cms/logout/")

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", first.session)
        self.assertTrue(is_login_redirect(second.get("/cms/")))
        self.assertNotIn("_auth_user_id", second.session)
        self.assertFalse(Token.objects.filter(pk=token.pk).exists())
        self.assertFalse(LoginSession.objects.filter(user=staff).exists())

    def test_it_does_not_reach_another_users_browser(self):
        staff, colleague = make_user(is_staff=True), make_user(is_staff=True)
        mine, theirs = Client(), Client()
        mine.force_login(staff)
        theirs.force_login(colleague)

        mine.post("/cms/logout/")

        self.assertEqual(theirs.get("/cms/").status_code, 200)

    def test_signing_in_again_afterwards_works_in_either_browser(self):
        staff = make_user(is_staff=True)
        browser = Client()
        browser.force_login(staff)
        sign_out_everywhere(staff)
        self.assertTrue(is_login_redirect(browser.get("/cms/")))

        browser.force_login(staff)

        self.assertEqual(browser.get("/cms/").status_code, 200)
