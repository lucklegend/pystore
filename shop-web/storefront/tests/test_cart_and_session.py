from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.test import SimpleTestCase

from storefront.cart import CART_KEY, MAX_QUANTITY, Cart
from storefront.session import current_token, current_user, refresh_user, sign_in, sign_out


class CartTests(SimpleTestCase):
    def setUp(self):
        self.session = SessionStore()
        self.cart = Cart(self.session)

    def test_starts_empty(self):
        self.assertEqual(self.cart.lines, {})
        self.assertEqual(self.cart.count, 0)

    def test_add_accumulates_quantity(self):
        self.cart.add(5)
        self.cart.add(5, 2)
        self.cart.add(7, 4)

        self.assertEqual(self.cart.lines, {5: 3, 7: 4})
        self.assertEqual(self.cart.count, 7)

    def test_quantity_is_capped(self):
        self.cart.add(5, MAX_QUANTITY)
        self.cart.add(5, 10)

        self.assertEqual(self.cart.lines, {5: MAX_QUANTITY})

    def test_set_replaces_quantity_and_zero_or_less_removes(self):
        self.cart.add(5, 3)
        self.cart.set(5, 1)
        self.assertEqual(self.cart.lines, {5: 1})

        self.cart.set(5, 0)
        self.cart.set(6, -2)
        self.assertEqual(self.cart.lines, {})

    def test_remove_and_clear(self):
        self.cart.add(1)
        self.cart.add(2)

        self.cart.remove(1)
        self.assertEqual(self.cart.lines, {2: 1})

        self.cart.clear()
        self.assertEqual(self.cart.lines, {})

    def test_keep_only_drops_other_products(self):
        for product_id in (1, 2, 3):
            self.cart.add(product_id)

        self.cart.keep_only({1, 3, 99})

        self.assertEqual(self.cart.lines, {1: 1, 3: 1})

    def test_stores_string_keys_and_marks_session_modified(self):
        self.session.modified = False

        self.cart.add(5, 2)

        self.assertEqual(self.session[CART_KEY], {"5": 2})
        self.assertTrue(self.session.modified)

    def test_survives_a_session_round_trip(self):
        self.cart.add(5, 2)
        self.session.save()

        reloaded = Cart(SessionStore(session_key=self.session.session_key))

        self.assertEqual(reloaded.lines, {5: 2})


class ShopSessionTests(SimpleTestCase):
    def setUp(self):
        self.session = SessionStore()
        self.session["unrelated"] = "keep me"
        self.session.save()

    def test_sign_in_stores_token_and_user(self):
        sign_in(self.session, "tok", {"username": "alice"})

        self.assertEqual(current_token(self.session), "tok")
        self.assertEqual(current_user(self.session), {"username": "alice"})

    def test_refresh_user_replaces_the_user_and_keeps_the_token(self):
        sign_in(self.session, "tok", {"username": "alice", "full_name": ""})

        refresh_user(self.session, {"username": "alice", "full_name": "Alice Reyes"})

        self.assertEqual(current_token(self.session), "tok")
        self.assertEqual(current_user(self.session), {"username": "alice", "full_name": "Alice Reyes"})

    def test_refresh_user_with_an_equal_record_does_not_mark_the_session_modified(self):
        # CR-2: any assignment resends the signed cookie, which can carry a stale cart over another tab's.
        sign_in(self.session, "tok", {"username": "alice", "full_name": "Alice Reyes"})
        self.session.modified = False

        refresh_user(self.session, {"username": "alice", "full_name": "Alice Reyes"})

        self.assertFalse(self.session.modified)

    def test_refresh_user_with_a_changed_record_marks_the_session_modified(self):
        sign_in(self.session, "tok", {"username": "alice", "full_name": ""})
        self.session.modified = False

        refresh_user(self.session, {"username": "alice", "full_name": "Alice Reyes"})

        self.assertTrue(self.session.modified)

    def test_refresh_user_without_a_token_leaves_no_user(self):
        refresh_user(self.session, {"username": "alice"})

        self.assertIsNone(current_user(self.session))

    def test_sign_out_removes_only_shop_keys(self):
        sign_in(self.session, "tok", {"username": "alice"})

        sign_out(self.session)

        self.assertIsNone(current_token(self.session))
        self.assertIsNone(current_user(self.session))
        self.assertEqual(self.session["unrelated"], "keep me")

    def test_sign_out_empties_the_cart(self):
        sign_in(self.session, "tok", {"username": "alice"})
        Cart(self.session).add(5, 2)

        sign_out(self.session)

        self.assertNotIn(CART_KEY, self.session)
        self.assertEqual(Cart(self.session).count, 0)

    def test_sign_out_when_not_signed_in_is_harmless(self):
        sign_out(self.session)

        self.assertIsNone(current_user(self.session))
