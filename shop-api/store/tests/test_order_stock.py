"""An order's stock follows its status: held from checkout, returned once when it is cancelled, and gone once shipped,
whichever way staff, the shopper or the expiry job move the order."""
from datetime import timedelta
from io import StringIO
from itertools import product as sequences
from unittest.mock import patch

from django.contrib.messages import ERROR, WARNING
from django.core.management import call_command
from django.utils import timezone

from store.admin import OrderAdmin
from store.models import Order, Payment, Product
from store.payments import mark_refunded
from store.services import cancel_order, place_order

from .factories import make_address, make_payment, make_product, make_user
from .test_admin_order_status import OrderStatusTestCase, row
from .test_admin_payments import CHANGELIST, posted_form

IN_STOCK = 10
ORDERED = 3


class OrderStockTestCase(OrderStatusTestCase):
    def setUp(self):
        super().setUp()
        self.shopper = make_user()
        self.address = make_address(self.shopper)

    def place(self) -> tuple[Order, Product]:
        """An order placed as a shopper places it, so its stock really is taken."""
        item = make_product(stock=IN_STOCK)
        return place_order(self.shopper, [(item.pk, ORDERED)], self.address.pk), item

    def set_status(self, order: Order, status: str):
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        return self.client.post(self.change_url(order), data | {"status": [status], "_save": ["Save"]}, follow=True)

    def refund(self, order: Order) -> None:
        mark_refunded([make_payment(order, f"cs_{order.pk}", status=Payment.Status.PAID).pk])

    def assert_stock(self, item: Product, expected: int) -> None:
        item.refresh_from_db()
        self.assertEqual(item.stock, expected)


class StaffCancelReturnsStockTests(OrderStockTestCase):
    def test_cancelling_a_paid_and_refunded_order_returns_its_stock(self):
        order, item = self.place()
        self.set_status(order, "paid")
        self.refund(order)
        self.assert_stock(item, IN_STOCK - ORDERED)

        self.set_status(order, "cancelled")

        self.assert_status(order, Order.Status.CANCELLED)
        self.assert_stock(item, IN_STOCK)

    def test_the_changelist_returns_it_too_for_each_order_cancelled(self):
        (a, item_a), (b, item_b), (kept, item_kept) = self.place(), self.place(), self.place()
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")

        self.client.post(
            CHANGELIST,
            data | {f"{row(data, a)}-status": ["cancelled"], f"{row(data, b)}-status": ["cancelled"], "_save": ["Save"]},
        )

        self.assert_stock(item_a, IN_STOCK)
        self.assert_stock(item_b, IN_STOCK)
        self.assert_stock(item_kept, IN_STOCK - ORDERED)

    def test_cancelling_a_shipped_order_returns_nothing_and_says_so(self):
        order, item = self.place()
        self.set_status(order, "shipped")

        response = self.set_status(order, "cancelled")

        self.assert_status(order, Order.Status.CANCELLED)
        self.assert_stock(item, IN_STOCK - ORDERED)
        self.assertIn(
            (
                WARNING,
                f"Order #{order.pk} was shipped, so its stock wasn't returned. "
                "If the goods are back, add them to the stock in Products.",
            ),
            self.notices(response),
        )


class RevivingTests(OrderStockTestCase):
    """Staff may keep a cancelled order whose late payment landed. It needs its stock again."""

    def test_moving_a_cancelled_order_to_paid_takes_its_stock_again(self):
        order, item = self.place()
        cancel_order(order, None)
        self.assert_stock(item, IN_STOCK)

        self.set_status(order, "paid")

        self.assert_status(order, Order.Status.PAID)
        self.assert_stock(item, IN_STOCK - ORDERED)

    def test_it_stays_cancelled_when_its_stock_has_been_sold_since(self):
        order, item = self.place()
        cancel_order(order, None)
        Product.objects.filter(pk=item.pk).update(stock=ORDERED - 1)

        response = self.set_status(order, "shipped")

        self.assert_status(order, Order.Status.CANCELLED)
        self.assert_stock(item, ORDERED - 1)
        self.assertEqual(
            self.notices(response),
            [(
                ERROR,
                f"Order #{order.pk} was left as Cancelled, because its stock was returned and there isn't enough now. "
                f"Only {ORDERED - 1} of '{item.name}' left in stock.",
            )],
        )


class NoWayRoundTests(OrderStockTestCase):
    def test_a_shipped_and_refunded_order_moved_to_paid_then_pending_returns_nothing_when_it_expires(self):
        order, item = self.place()
        self.set_status(order, "shipped")
        self.refund(order)
        self.set_status(order, "paid")
        self.set_status(order, "pending")
        self.assert_status(order, Order.Status.PENDING)
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=30))

        call_command("expire_unpaid_orders", stdout=StringIO())

        self.assert_status(order, Order.Status.CANCELLED)
        self.assert_stock(item, IN_STOCK - ORDERED)

    def test_a_cancelled_and_refunded_order_moved_to_paid_then_pending_returns_its_stock_once(self):
        order, item = self.place()
        cancel_order(order, None)
        self.refund(order)
        self.set_status(order, "paid")
        self.set_status(order, "pending")
        self.assert_status(order, Order.Status.PENDING)

        cancel_order(order, None)

        self.assert_stock(item, IN_STOCK)

    def test_no_sequence_of_staff_changes_returns_stock_twice_or_after_shipping(self):
        for steps in sequences(Order.Status.values, repeat=3):
            with self.subTest(steps=steps):
                order, item = self.place()
                shipped = False
                for step in steps:
                    self.set_status(order, step)
                    order.refresh_from_db()
                    shipped = shipped or order.status == Order.Status.SHIPPED
                    returned = order.status == Order.Status.CANCELLED and not shipped
                    self.assert_stock(item, IN_STOCK if returned else IN_STOCK - ORDERED)
                if order.status == Order.Status.PENDING:
                    cancel_order(order, None)
                    self.assert_stock(item, IN_STOCK - ORDERED if shipped else IN_STOCK)


class StaleSaveTests(OrderStockTestCase):
    def test_saving_a_page_loaded_before_the_shopper_cancelled_keeps_the_stock_returned(self):
        order, item = self.place()
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        save_form = OrderAdmin.save_form

        def cancel_then_save_form(model_admin, request, form, change):
            # After the order was loaded for this post, so the form's copy still says its stock is held.
            cancel_order(Order.objects.get(pk=order.pk), None)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=cancel_then_save_form):
            self.client.post(self.change_url(order), data | {"_save": ["Save"]})
        self.assert_status(order, Order.Status.CANCELLED)
        self.set_status(order, "paid")
        self.set_status(order, "cancelled")

        self.assert_stock(item, IN_STOCK)
