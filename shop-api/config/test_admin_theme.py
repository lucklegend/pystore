"""The admin's Material look: every page links every sheet, every sheet and url() resolves, and the colours stay legible.

The pairs are the design's text, control and focus pairs: 4.5:1 for text, 3:1 for controls. The colours are read from the first block
of static/shop_admin/css/tokens.css, whose hex values are the only source: nothing is copied here.
"""
import posixpath
import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase

from store.tests.factories import make_user

CSS_FOLDER = "shop_admin/css/"
TOKENS = settings.BASE_DIR / "static" / "shop_admin" / "css" / "tokens.css"
DJANGO_LAST_SHEET = "admin/css/responsive.css"

LINK = re.compile(r"""<link\s[^>]*rel=["']stylesheet["'][^>]*href=["']([^"']+)["']""")
URL = re.compile(r"""url\(\s*(["']?)(.*?)\1\s*\)""")
COMMENT = re.compile(r"/\*.*?\*/", re.S)
TOKEN = re.compile(r"(--[\w-]+):\s*light-dark\(\s*(#[0-9a-fA-F]{6})\s*,\s*(#[0-9a-fA-F]{6})\s*\)")

TEXT_RATIO = 4.5
CONTROL_RATIO = 3

SURFACES = ("page", "card", "inset", "popover")
TEXT_PAIRS = (
    *(("on-surface", surface) for surface in (*SURFACES, "secondary-container")),
    *(("on-surface-variant", surface) for surface in (*SURFACES, "secondary-container")),
    *(("primary", surface) for surface in (*SURFACES, "secondary-container")),
    *(("error", surface) for surface in ("page", "card", "inset")),
    ("on-primary", "primary"),
    ("on-secondary", "secondary"),
    ("on-error", "error"),
    ("on-primary-container", "primary-container"),
    ("on-primary-container", "card"),
    ("on-primary-container", "page"),
    ("on-secondary-container", "secondary-container"),
    ("on-tertiary-container", "tertiary-container"),
    ("on-error-container", "error-container"),
    ("on-warning-container", "warning-container"),
)
# Edges and icons of controls, and the focus ring. outline-variant is left out on purpose: it only draws card edges.
CONTROL_PAIRS = (
    *(("outline", surface) for surface in SURFACES),
    ("on-surface-variant", "card"),
    ("on-surface-variant", "secondary-container"),
    *(("primary", surface) for surface in (*SURFACES, "secondary-container")),
    ("error", "card"),
    ("warning", "card"),
)


def token_block() -> str:
    """The first rule of tokens.css, comments removed. Later blocks hold forced-colours system colours, not hex."""
    css = COMMENT.sub("", TOKENS.read_text(encoding="utf-8"))
    return css[css.index("{") : css.index("}")]


def colours() -> dict[str, tuple[str, str]]:
    return {name: (light, dark) for name, light, dark in TOKEN.findall(token_block())}


def property_name(role: str) -> str:
    if role in SURFACES:
        return f"--shop-surface-{role}"
    if "warning" in role:
        return f"--shop-color-{role}"
    return f"--md-sys-color-{role}"


def luminance(hex_colour: str) -> float:
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(int(hex_colour[index : index + 2], 16)) for index in (1, 3, 5))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def sheets_in_folder() -> set[str]:
    paths = {
        path.replace("\\", "/")
        for finder in finders.get_finders()
        for path, _storage in finder.list([])
    }
    return {path for path in paths if path.startswith(CSS_FOLDER) and path.endswith(".css")}


def static_path(href: str) -> str | None:
    """The path under static/ that an href points at, or None when it points anywhere else."""
    parts = urlsplit(href)
    if parts.scheme or parts.netloc or not parts.path.startswith(f"/{settings.STATIC_URL.lstrip('/')}"):
        return None
    return parts.path.removeprefix(f"/{settings.STATIC_URL.lstrip('/')}")


class ContrastTests(SimpleTestCase):
    def check(self, pairs, minimum: float) -> None:
        palette = colours()
        for foreground, background in pairs:
            for theme, index in (("light", 0), ("dark", 1)):
                with self.subTest(foreground=foreground, background=background, theme=theme):
                    names = property_name(foreground), property_name(background)
                    for name in names:
                        self.assertIn(name, palette, f"{name} is not a light-dark() hex in the first block of tokens.css")
                    ratio = contrast(palette[names[0]][index], palette[names[1]][index])
                    self.assertGreaterEqual(ratio, minimum, f"{foreground} on {background} is {ratio:.2f}:1")

    def test_text_pairs_reach_4_5_to_1_in_both_themes(self):
        self.check(TEXT_PAIRS, TEXT_RATIO)

    def test_control_and_focus_pairs_reach_3_to_1_in_both_themes(self):
        self.check(CONTROL_PAIRS, CONTROL_RATIO)

    def test_tokens_are_read_from_hex_values(self):
        self.assertGreater(len(colours()), 20)
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21)


class OurSheetsTests(SimpleTestCase):
    def test_the_folder_holds_sheets(self):
        self.assertTrue(sheets_in_folder())

    def test_every_url_in_our_css_is_local_and_resolves(self):
        for sheet in sorted(sheets_in_folder()):
            css = COMMENT.sub("", Path(finders.find(sheet)).read_text(encoding="utf-8"))
            for _quote, target in URL.findall(css):
                if target.startswith(("data:", "#")):
                    continue
                with self.subTest(sheet=sheet, url=target):
                    parts = urlsplit(target)
                    self.assertFalse(parts.scheme or parts.netloc, "an absolute or external address")
                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(sheet), parts.path))
                    self.assertIsNotNone(finders.find(resolved), f"{resolved} is not found by the static finders")


class PageLinksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user(is_staff=True)
        cls.admin.is_superuser = True
        cls.admin.save()

    def hrefs(self, url: str, *, logged_in: bool = True) -> list[str]:
        if logged_in:
            self.client.force_login(self.admin)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return LINK.findall(response.content.decode())

    def check_page(self, url: str, *, logged_in: bool = True) -> None:
        hrefs = self.hrefs(url, logged_in=logged_in)
        ours = [path for path in map(static_path, hrefs) if path and path.startswith(CSS_FOLDER)]
        self.assertCountEqual(ours, sorted(sheets_in_folder()), "the page links the folder's sheets once each")
        django_last = [index for index, href in enumerate(hrefs) if static_path(href) == DJANGO_LAST_SHEET]
        self.assertEqual(len(django_last), 1, f"{DJANGO_LAST_SHEET} is linked once")
        for index, href in enumerate(hrefs):
            if (static_path(href) or "").startswith(CSS_FOLDER):
                self.assertGreater(index, django_last[0], f"{href} comes after {DJANGO_LAST_SHEET}")

    def test_login_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/login/", logged_in=False)

    def test_index_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/")

    def test_a_list_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/store/order/")

    def test_a_form_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/store/product/add/")

    def test_a_popup_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/store/product/add/?_popup=1")

    def test_the_merge_tags_page_links_every_sheet_once_after_responsive(self):
        self.check_page("/admin/taggit/tag/merge-tags/")

    def test_every_linked_sheet_is_local_and_resolves(self):
        for href in self.hrefs("/admin/"):
            with self.subTest(href=href):
                path = static_path(href)
                self.assertIsNotNone(path, "an absolute, external or non-static address")
                self.assertIsNotNone(finders.find(path), f"{path} is not found by the static finders")
