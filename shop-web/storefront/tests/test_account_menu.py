"""The account menu under "Hi, <username>": scoped by parsing the page, not by substring order."""
from html.parser import HTMLParser

from .helpers import CUSTOMER, STAFF, StorefrontTestCase

VOID = {"input", "br", "img", "meta", "link", "hr"}


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []
        self.text = []

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def find_all(self, tag):
        return [node for node in self.walk() if node.tag == tag]

    def find_by_id(self, node_id):
        return next((node for node in self.walk() if node.attrs.get("id") == node_id), None)

    def find_by_class(self, name):
        return next((node for node in self.walk() if name in (node.attrs.get("class") or "").split()), None)

    def own_text(self):
        return " ".join("".join(part for node in self.walk() for part in node.text).split())


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = Node("root", [], None)
        self.current = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_endtag(self, tag):
        node = self.current
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.current = node.parent

    def handle_data(self, data):
        self.current.text.append(data)


def parse(response):
    builder = TreeBuilder()
    builder.feed(response.content.decode())
    return builder.root


def labels(container):
    return [link.own_text() for link in container.find_all("a")]


class AccountMenuTests(StorefrontTestCase):
    def page_for(self, user=None):
        if user:
            self.log_in(user)
        return parse(self.client.get("/shop/"))

    def test_visitors_get_no_menu_and_still_see_log_in_and_sign_up(self):
        root = self.page_for()

        self.assertIsNone(root.find_by_id("account-menu"))
        self.assertEqual([node for node in root.find_all("button") if "account-toggle" in node.attrs.get("class", "")], [])
        actions = root.find_by_class("nav-actions")
        self.assertIn("Log in", labels(actions))
        self.assertIn("Sign up", labels(actions))

    def test_signed_in_users_get_a_popover_toggle_that_points_at_the_menu(self):
        for user in (CUSTOMER, STAFF):
            with self.subTest(user=user["username"]):
                root = self.page_for(user)

                menu = root.find_by_id("account-menu")
                toggle = root.find_by_class("account-toggle")

                self.assertIsNotNone(menu)
                self.assertIn("popover", menu.attrs)
                self.assertEqual(toggle.tag, "button")
                self.assertEqual(toggle.attrs["type"], "button")
                self.assertEqual(toggle.attrs["popovertarget"], menu.attrs["id"])
                self.assertEqual(toggle.own_text(), f"Hi, {user['username']}")
                self.assertNotIn("role", menu.attrs)

    def test_signed_in_users_no_longer_see_log_in_and_sign_up(self):
        actions = self.page_for(CUSTOMER).find_by_class("nav-actions")

        self.assertNotIn("Log in", labels(actions))
        self.assertNotIn("Sign up", labels(actions))

    def test_the_menu_lists_account_addresses_and_log_out_in_that_order(self):
        for user in (CUSTOMER, STAFF):
            with self.subTest(user=user["username"]):
                items = self.page_for(user).find_by_id("account-menu").find_all("li")

                self.assertEqual([item.own_text() for item in items], ["Account", "Addresses", "Log out"])
                self.assertEqual(
                    [link.attrs["href"] for link in items[0].find_all("a") + items[1].find_all("a")],
                    ["/account/", "/account/addresses/"],
                )

    def test_log_out_in_the_menu_is_a_post_form_with_a_csrf_token(self):
        for user in (CUSTOMER, STAFF):
            with self.subTest(user=user["username"]):
                menu = self.page_for(user).find_by_id("account-menu")

                (form,) = menu.find_all("form")
                token = [node for node in form.find_all("input") if node.attrs.get("name") == "csrfmiddlewaretoken"]

                self.assertEqual(form.attrs["method"].lower(), "post")
                self.assertEqual(form.attrs["action"], "/account/logout/")
                self.assertEqual(len(token), 1)
                self.assertTrue(token[0].attrs["value"])
                self.assertEqual([button.attrs.get("type") for button in form.find_all("button")], ["submit"])

    def test_there_is_exactly_one_log_out_form_on_the_page(self):
        root = self.page_for(CUSTOMER)

        forms = [form for form in root.find_all("form") if form.attrs.get("action") == "/account/logout/"]

        self.assertEqual(len(forms), 1)


class NavLinksAfterTheMoveTests(StorefrontTestCase):
    def nav_labels(self, user):
        self.log_in(user)
        return labels(parse(self.client.get("/shop/")).find_by_class("nav-links"))

    def test_account_and_addresses_left_the_top_bar_but_orders_stayed_for_a_shopper(self):
        links = self.nav_labels(CUSTOMER)

        self.assertIn("Orders", links)
        self.assertNotIn("Account", links)
        self.assertNotIn("Addresses", links)
        self.assertNotIn("Manage", links)
        self.assertNotIn("CMS", links)

    def test_staff_keep_orders_manage_and_cms_in_the_top_bar(self):
        links = self.nav_labels(STAFF)

        self.assertEqual(links[-3:], ["Orders", "Manage", "CMS"])
        self.assertNotIn("Account", links)
        self.assertNotIn("Addresses", links)

    def test_visitors_see_neither_orders_nor_the_moved_links_in_the_top_bar(self):
        links = labels(parse(self.client.get("/shop/")).find_by_class("nav-links"))

        for label in ("Orders", "Account", "Addresses", "Manage", "CMS"):
            self.assertNotIn(label, links)
