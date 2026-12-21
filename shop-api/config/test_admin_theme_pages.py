"""The admin's Material look, seen from the pages: what the base template brings, what it must not break, what it ships.

test_admin_theme.py holds the sheets (linked once, after Django's, resolving, legible). These tests hold the rest of the
plan's risks that need no browser: the site's name, the shop's own pages still working under the new base, no address
outside the project in anything we ship, and the sheets surviving the hashed storage production uses.
"""
import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase

from config.test_admin_theme import COMMENT, CSS_FOLDER, LINK, sheets_in_folder, static_path
from store.models import Order, Payment
from store.tests.factories import make_order, make_payment, make_product, make_user

SHOP_FOLDER = settings.BASE_DIR / "static" / "shop_admin"
ADMIN_TEMPLATES = settings.BASE_DIR / "templates" / "admin"
EXTERNAL = re.compile(r"""(?:https?:)?//[\w-]+(?:\.[\w-]+)+""")
SVG_NS = "http://www.w3.org/2000/svg"
SAFE_SVG_TAGS = {"svg", "path"}
TITLE = re.compile(r"<title>(.*?)</title>", re.S)


def linked_sheets(html: str) -> list[str]:
    """The names of our sheets in the order the page links them."""
    paths = (static_path(href) or "" for href in LINK.findall(html))
    return [path.removeprefix(CSS_FOLDER) for path in paths if path.startswith(CSS_FOLDER)]


class SiteNameTests(TestCase):
    NAME = "Offsure Shop admin"

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user(is_staff=True)
        cls.admin.is_superuser = True
        cls.admin.save()

    def test_the_login_page_is_titled_with_the_shop_name(self):
        html = self.client.get("/admin/login/").content.decode()

        self.assertIn(self.NAME, TITLE.search(html).group(1))
        self.assertIn(self.NAME, html.split('id="site-name"', 1)[1].split("</div>", 1)[0])

    def test_the_index_names_the_site_in_the_title_and_the_header_and_calls_itself_shop_admin(self):
        self.client.force_login(self.admin)

        html = self.client.get("/admin/").content.decode()

        self.assertIn(self.NAME, TITLE.search(html).group(1))
        self.assertIn(self.NAME, html.split('id="site-name"', 1)[1].split("</div>", 1)[0])
        self.assertEqual(TITLE.search(html).group(1).strip(), f"Shop admin | {self.NAME}")

    def test_no_page_still_carries_djangos_stock_name(self):
        self.client.force_login(self.admin)

        for url in ("/admin/login/", "/admin/", "/admin/store/order/"):
            with self.subTest(url=url):
                self.assertNotIn("Django administration", self.client.get(url).content.decode())


class SheetOrderTests(TestCase):
    """The tokens and typography come first, as later sheets read them, and a sheet split from another follows it directly."""

    def sheets(self) -> list[str]:
        return linked_sheets(self.client.get("/admin/login/").content.decode())

    def test_tokens_then_typography_lead_and_every_split_sheet_follows_its_parent(self):
        sheets = self.sheets()

        self.assertEqual(sheets[:2], ["tokens.css", "typography.css"])
        for parent, child in (("change-list.css", "pagination.css"), ("widgets.css", "selector-and-files.css")):
            with self.subTest(parent=parent):
                self.assertEqual(sheets.index(child), sheets.index(parent) + 1)

    def test_the_shared_sheets_follow_the_lead_in_and_every_other_sheet_comes_after_them(self):
        # Pinning the block, not naming page sheets, catches a sheet added or moved anywhere above the shared ones.
        self.assertEqual(self.sheets()[2:6], ["shell.css", "surfaces.css", "controls.css", "icons.css"])


class PagesUnderTheNewBaseTests(TestCase):
    """Our pages extend Django's change_list.html and so on, and so reach the new base. They still show their content."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user(is_staff=True)
        cls.admin.is_superuser = True
        cls.admin.save()
        cls.shopper = make_user("shopper")
        cls.order = make_order(cls.shopper, [(make_product(price="10.00"), 2)], status=Order.Status.PAID)
        cls.payment = make_payment(
            cls.order, "cs_theme", status=Payment.Status.PAID, provider_payment_id="pay_theme", paid_at=cls.order.created_at
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_the_per_page_menu_is_still_in_the_list_footer_and_navigates_without_being_submitted(self):
        html = self.client.get("/admin/store/order/").content.decode()
        label = html.split('<label class="per-page">', 1)[1].split("</label>", 1)[0]

        self.assertIn("<select onchange=", label)
        self.assertNotIn("name=", label.split("<option", 1)[0])
        self.assertIn("selected", label)
        self.assertEqual(linked_sheets(html).count("pagination.css"), 1)

    def test_the_payments_totals_still_render_with_the_stylesheet_that_holds_them(self):
        response = self.client.get("/admin/store/payment/")
        html = response.content.decode()

        self.assertContains(response, "Totals for this list")
        self.assertContains(response, 'class="payment-totals-scroll"')
        self.assertIn("payment-totals.css", linked_sheets(html))
        self.assertNotIn("<style", html.split("Totals for this list", 1)[0].rsplit("<head", 1)[-1])

    def test_the_payments_totals_put_the_paid_money_in_the_received_column(self):
        response = self.client.get("/admin/store/payment/")

        self.assertEqual(response.context["payment_totals"][0].received_count, 1)
        self.assertContains(response, "20.00 PHP")

    def test_the_refund_confirmation_still_renders_and_links_the_sheets_without_deleting_anything(self):
        response = self.client.post(
            "/admin/store/payment/",
            {"_selected_action": [str(self.payment.pk)], "action": "mark_refunded_action"},
        )
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn("<h1>Mark 1 payment as refunded</h1>", html)
        self.assertIn('value="Yes, mark as refunded"', html)
        self.assertIn("confirmations.css", linked_sheets(html))
        self.assertIn("mark-refunded-confirmation", html)
        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.refunded_at)

    def test_the_refund_confirmation_is_not_styled_as_a_delete(self):
        response = self.client.post(
            "/admin/store/payment/",
            {"_selected_action": [str(self.payment.pk)], "action": "mark_refunded_action"},
        )

        self.assertNotIn("delete-confirmation", response.content.decode())

    def test_no_inline_style_block_or_style_attribute_comes_back_to_the_list_pages(self):
        for url in ("/admin/store/payment/", "/admin/store/order/"):
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                self.assertNotIn("<style", html)
                self.assertIn('class="paginator"', html)
                self.assertNotIn('style="', html.split('class="paginator"', 1)[1].split("</p>", 1)[0])


class NothingFromOutsideTests(SimpleTestCase):
    """The admin is closed to the world's fonts and CDNs: everything it needs ships in the repository."""

    def test_our_templates_name_no_host(self):
        for path in sorted(ADMIN_TEMPLATES.rglob("*.html")):
            with self.subTest(template=path.name):
                text = COMMENT.sub("", path.read_text(encoding="utf-8"))
                text = re.sub(r"\{#.*?#\}|\{% comment %\}.*?\{% endcomment %\}", "", text, flags=re.S)
                self.assertEqual(EXTERNAL.findall(text), [])

    def test_our_sheets_name_no_host_even_outside_url(self):
        for name in sorted(sheets_in_folder()):
            with self.subTest(sheet=name):
                css = COMMENT.sub("", Path(finders.find(name)).read_text(encoding="utf-8"))
                self.assertEqual(EXTERNAL.findall(css), [])
                self.assertNotIn("@import", css)

    def test_our_icons_carry_no_script_and_no_outside_reference(self):
        icons = sorted((SHOP_FOLDER / "icons").glob("*.svg"))

        self.assertTrue(icons)
        for path in icons:
            with self.subTest(icon=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)<!(?:doctype|entity)")
                self.assertNotIn("javascript:", text.lower())
                self.assertEqual(EXTERNAL.findall(text.replace(f'xmlns="{SVG_NS}"', "")), [])
                root = ElementTree.fromstring(text)
                for element in root.iter():
                    tag = element.tag.removeprefix(f"{{{SVG_NS}}}")
                    self.assertIn(tag, SAFE_SVG_TAGS)
                    for attribute in element.attrib:
                        self.assertFalse(attribute.lower().startswith("on"), attribute)
                        self.assertNotIn(attribute.rpartition("}")[2], ("href", "src"))

    def test_the_fonts_ship_with_their_licence(self):
        self.assertTrue(list((SHOP_FOLDER / "fonts").glob("*.woff2")))
        self.assertTrue((SHOP_FOLDER / "fonts" / "LICENSE").is_file())
        self.assertTrue((SHOP_FOLDER / "icons" / "LICENSE").is_file())

    def test_nothing_of_ours_sits_under_djangos_own_static_folder(self):
        self.assertFalse((settings.BASE_DIR / "static" / "admin").exists())


class HashedStorageTests(SimpleTestCase):
    """With DJANGO_DEBUG off the sheets go through the manifest storage, which fails on a url() that points nowhere."""

    def collect(self, location: str) -> ManifestStaticFilesStorage:
        storage = ManifestStaticFilesStorage(location=location, base_url="/static/")
        paths = {}
        for path in sorted(SHOP_FOLDER.rglob("*")):
            if path.is_file():
                name = f"shop_admin/{path.relative_to(SHOP_FOLDER).as_posix()}"
                storage.save(name, ContentFile(path.read_bytes()))
                paths[name] = (storage, name)
        for _original, _hashed, processed in storage.post_process(paths, dry_run=False):
            if isinstance(processed, Exception):
                raise processed
        return storage

    def test_every_sheet_font_and_icon_is_hashed_and_every_url_in_the_sheets_is_rewritten_to_a_hashed_file(self):
        with tempfile.TemporaryDirectory() as location:
            storage = self.collect(location)

            for name in sorted(sheets_in_folder()):
                with self.subTest(sheet=name):
                    hashed = storage.stored_name(name)
                    self.assertNotEqual(hashed, name)
                    css = COMMENT.sub("", storage.open(hashed).read().decode("utf-8"))
                    for target in re.findall(r"""url\(\s*["']?([^"')]+)""", css):
                        if target.startswith(("data:", "#")):
                            continue
                        self.assertRegex(target.split("?")[0].split("#")[0], r"\.[0-9a-f]{12}\.\w+$")

    def test_the_fonts_the_type_sheet_asks_for_are_among_the_hashed_files(self):
        with tempfile.TemporaryDirectory() as location:
            storage = self.collect(location)

            css = COMMENT.sub("", storage.open(storage.stored_name("shop_admin/css/typography.css")).read().decode())
            fonts = re.findall(r"""url\(\s*["']?([^"')]+\.woff2)""", css)
            self.assertTrue(fonts)
            for font in fonts:
                with self.subTest(font=font):
                    self.assertTrue((Path(location) / "shop_admin" / "fonts" / Path(font).name).is_file())
