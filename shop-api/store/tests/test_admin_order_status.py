"""The order admin's status edits: only a status staff changed is saved, and only on a page showing the current one,
a paid, shipped or cancelled order can't go back to pending, cancelling one flags its unrefunded payment for a refund, leaving cancelled
with a payment still flagged warns, and a refused status is neither logged nor reported as saved."""
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import ERROR, SUCCESS, WARNING

from store.admin import OrderAdmin
from store.models import Order, Payment
from store.payments import mark_refunded
from store.services import cancel_order

from .factories import make_payment
from .test_admin_payments import CHANGELIST, PaymentAdminTestCase, pay, posted_form

NO_UNPAYING = "This order has a paid payment, so it can't go back to pending."
NO_UNSHIPPING = "A shipped order can't go back to pending."
NO_UNCANCELLING = "A cancelled order can't go back to pending."
STALE = "Order #{} changed while you were editing it, so its status wasn't saved. Reload the page and try again."
STILL_FLAGGED = "Order #{} still has a payment marked as needing a refund. Untick it if no refund is due."


def row(data: dict[str, list[str]], order: Order) -> str:
    """The changelist form prefix of the order's row, such as "form-0"."""
    for name, values in data.items():
        if name.endswith("-id") and values == [str(order.pk)]:
            return name.removesuffix("-id")
    raise AssertionError(f"order {order.pk} is not on the page")


class OrderStatusTestCase(PaymentAdminTestCase):
    def change_url(self, order: Order) -> str:
        return f"{CHANGELIST}{order.pk}/change/"

    def notices(self, response) -> list[tuple[int, str]]:
        return [(message.level, message.message) for message in response.context["messages"]]

    def assert_status(self, order: Order, status: str) -> None:
        order.refresh_from_db()
        self.assertEqual(order.status, status)


class StaleSaveTests(OrderStatusTestCase):
    def test_a_changelist_row_staff_left_alone_keeps_a_payment_made_since_the_page_loaded(self):
        a = self.order()
        payment = make_payment(a, "cs_a")
        b = self.order()
        page = self.client.get(CHANGELIST)
        self.assertContains(page, "initial-form-0-status")
        data = posted_form(page, "changelist-form")
        pay(payment)
        self.assert_status(a, Order.Status.PAID)

        response = self.client.post(CHANGELIST, data | {f"{row(data, b)}-status": ["shipped"], "_save": ["Save"]})

        self.assertEqual(response.status_code, 302)
        self.assert_status(a, Order.Status.PAID)
        self.assert_status(b, Order.Status.SHIPPED)

    def test_the_change_page_keeps_a_payment_made_since_the_page_loaded(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        self.assertEqual((data["status"], data["initial-status"]), (["pending"], ["pending"]))
        pay(payment)

        response = self.client.post(self.change_url(order), data | {"_save": ["Save"]})

        self.assertEqual(response.status_code, 302)
        self.assert_status(order, Order.Status.PAID)

    def test_the_change_page_keeps_a_payment_made_while_the_save_is_in_flight(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        save_form = OrderAdmin.save_form

        def pay_then_save_form(model_admin, request, form, change):
            # After the order was loaded and validated for this post, as a webhook would.
            pay(payment)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=pay_then_save_form):
            self.client.post(self.change_url(order), data | {"_save": ["Save"]})

        self.assert_status(order, Order.Status.PAID)


class UnpayingTests(OrderStatusTestCase):
    def post_pending(self, order: Order):
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        return self.client.post(self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]})

    def test_a_paid_order_with_a_paid_payment_cannot_be_set_back_to_pending(self):
        order = self.order(Order.Status.PAID)
        make_payment(order, "cs_1", status=Payment.Status.PAID)

        response = self.post_pending(order)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form.errors["status"], [NO_UNPAYING])
        self.assert_status(order, Order.Status.PAID)

    def test_the_changelist_refuses_it_too(self):
        order = self.order(Order.Status.PAID)
        make_payment(order, "cs_1", status=Payment.Status.PAID)
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")

        response = self.client.post(
            CHANGELIST, data | {f"{row(data, order)}-status": ["pending"], "_save": ["Save"]}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cl"].formset.errors, [{"status": [NO_UNPAYING]}])
        self.assert_status(order, Order.Status.PAID)

    def test_an_order_marked_paid_by_hand_with_no_payment_can_still_go_back(self):
        order = self.order(Order.Status.PAID)

        response = self.post_pending(order)

        self.assertEqual(response.status_code, 302)
        self.assert_status(order, Order.Status.PENDING)

    def test_an_order_whose_only_paid_payment_was_refunded_can_go_back_to_pending(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)
        mark_refunded([payment.pk])

        response = self.post_pending(order)

        self.assertEqual(response.status_code, 302)
        self.assert_status(order, Order.Status.PENDING)

    def test_a_second_unrefunded_paid_payment_still_keeps_the_order_from_going_back_to_pending(self):
        order = self.order(Order.Status.PAID)
        refunded = make_payment(order, "cs_1", status=Payment.Status.PAID, age_minutes=5)
        make_payment(order, "cs_2", status=Payment.Status.PAID)
        mark_refunded([refunded.pk])

        response = self.post_pending(order)

        self.assertEqual(response.context["adminform"].form.errors["status"], [NO_UNPAYING])
        self.assert_status(order, Order.Status.PAID)

    def test_a_payment_landing_after_validation_leaves_the_status_as_it_is(self):
        order = self.order(Order.Status.PAID)
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        save_form = OrderAdmin.save_form

        def pay_then_save_form(model_admin, request, form, change):
            # Between the formset's validation and save_model, as a webhook would.
            make_payment(order, "cs_late", status=Payment.Status.PAID)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=pay_then_save_form):
            response = self.client.post(
                CHANGELIST,
                data | {f"{row(data, order)}-status": ["pending"], "_save": ["Save"]},
                follow=True,
            )

        self.assert_status(order, Order.Status.PAID)
        self.assertIn(
            (ERROR, f"Order #{order.pk} has a paid payment, so its status was left as Paid."), self.notices(response)
        )


class UncancellingTests(OrderStatusTestCase):
    """Cancelling returned the stock. Back at pending, the order could be cancelled again and return it twice."""

    def cancelled_by_the_shopper(self) -> Order:
        return cancel_order(self.order(), None)

    def test_an_unpaid_cancelled_order_cannot_be_set_back_to_pending(self):
        order = self.cancelled_by_the_shopper()
        data = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form.errors["status"], [NO_UNCANCELLING])
        self.assert_status(order, Order.Status.CANCELLED)

    def test_a_cancelled_order_whose_payment_was_refunded_cannot_either(self):
        order = self.cancelled_by_the_shopper()
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        mark_refunded([payment.pk])
        data = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]})

        self.assertEqual(response.context["adminform"].form.errors["status"], [NO_UNCANCELLING])
        self.assert_status(order, Order.Status.CANCELLED)

    def test_the_changelist_refuses_it_too(self):
        order = self.cancelled_by_the_shopper()
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")

        response = self.client.post(
            CHANGELIST, data | {f"{row(data, order)}-status": ["pending"], "_save": ["Save"]}
        )

        self.assertEqual(response.context["cl"].formset.errors, [{"status": [NO_UNCANCELLING]}])
        self.assert_status(order, Order.Status.CANCELLED)

    def test_a_cancel_landing_after_validation_stands_without_the_rendered_status(self):
        order = self.order(Order.Status.PAID)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        del data["initial-status"]
        save_form = OrderAdmin.save_form

        def cancel_then_save_form(model_admin, request, form, change):
            # Between the form's validation and save_model, as another staff member would.
            Order.objects.filter(pk=order.pk).update(status=Order.Status.CANCELLED)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=cancel_then_save_form):
            response = self.client.post(
                self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]}, follow=True
            )

        self.assert_status(order, Order.Status.CANCELLED)
        self.assertEqual(
            self.notices(response), [(ERROR, f"Order #{order.pk} is cancelled, so it can't go back to pending.")]
        )


class UnshippingTests(OrderStatusTestCase):
    """The goods have left. Back at pending, the order could be cancelled and its stock returned as if they hadn't."""

    def shipped_then_refunded(self) -> Order:
        order = self.order(Order.Status.SHIPPED)
        mark_refunded([make_payment(order, "cs_1", status=Payment.Status.PAID).pk])
        return order

    def test_a_shipped_order_whose_payment_was_refunded_cannot_be_set_back_to_pending(self):
        order = self.shipped_then_refunded()
        data = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form.errors["status"], [NO_UNSHIPPING])
        self.assert_status(order, Order.Status.SHIPPED)

    def test_the_changelist_refuses_it_too_for_an_order_with_no_payment(self):
        order = self.order(Order.Status.SHIPPED)
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")

        response = self.client.post(
            CHANGELIST, data | {f"{row(data, order)}-status": ["pending"], "_save": ["Save"]}
        )

        self.assertEqual(response.context["cl"].formset.errors, [{"status": [NO_UNSHIPPING]}])
        self.assert_status(order, Order.Status.SHIPPED)

    def test_an_order_shipped_after_validation_stays_shipped_without_the_rendered_status(self):
        order = self.order(Order.Status.PAID)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        del data["initial-status"]
        save_form = OrderAdmin.save_form

        def ship_then_save_form(model_admin, request, form, change):
            # Between the form's validation and save_model, as another staff member would.
            Order.objects.filter(pk=order.pk).update(status=Order.Status.SHIPPED)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=ship_then_save_form):
            response = self.client.post(
                self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]}, follow=True
            )

        self.assert_status(order, Order.Status.SHIPPED)
        self.assertEqual(
            self.notices(response), [(ERROR, f"Order #{order.pk} is shipped, so it can't go back to pending.")]
        )


class StaffCancelTests(OrderStatusTestCase):
    def cancel(self, order: Order):
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        return self.client.post(
            self.change_url(order), data | {"status": ["cancelled"], "_save": ["Save"]}, follow=True
        )

    def test_cancelling_a_paid_order_flags_its_payment_for_a_refund(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)

        response = self.cancel(order)

        self.assert_status(order, Order.Status.CANCELLED)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertIn(
            (
                WARNING,
                f"Order #{order.pk} has a paid payment, now marked as needing a refund. "
                "Refund it from PayMongo's dashboard, then mark it refunded in Payments.",
            ),
            self.notices(response),
        )

    def test_cancelling_an_order_whose_paid_payment_was_refunded_flags_nothing(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)
        mark_refunded([payment.pk])

        response = self.cancel(order)

        self.assert_status(order, Order.Status.CANCELLED)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)
        self.assertIsNotNone(payment.refunded_at)
        self.assertNotIn(WARNING, [level for level, _ in self.notices(response)])

    def test_a_payment_already_flagged_stays_flagged_without_a_second_warning(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)

        response = self.cancel(order)

        self.assert_status(order, Order.Status.CANCELLED)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertNotIn(WARNING, [level for level, _ in self.notices(response)])

    def test_only_paid_payments_are_flagged(self):
        order = self.order()
        expired = make_payment(order, "cs_1", status=Payment.Status.EXPIRED)

        response = self.cancel(order)

        self.assert_status(order, Order.Status.CANCELLED)
        expired.refresh_from_db()
        self.assertFalse(expired.needs_refund)
        self.assertNotIn(WARNING, [level for level, _ in self.notices(response)])


class StalePageTests(OrderStatusTestCase):
    def test_staff_marking_paid_a_page_that_showed_pending_keeps_the_online_payment_made_meanwhile(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        pay(payment)
        recorded = Payment.objects.filter(pk=payment.pk).values().get()

        # Recording an offline payment.
        response = self.client.post(self.change_url(order), data | {"status": ["paid"], "_save": ["Save"]}, follow=True)

        self.assert_status(order, Order.Status.PAID)
        self.assertEqual(Payment.objects.filter(pk=payment.pk).values().get(), recorded)
        self.assertIn((ERROR, STALE.format(order.pk)), self.notices(response))

    def test_a_cancel_on_a_page_that_showed_paid_does_not_reflag_a_refund_another_staff_member_cleared(self):
        order = self.order(Order.Status.PAID)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        # Another staff member cancels it, refunds it in PayMongo and unticks Needs refund.
        Order.objects.filter(pk=order.pk).update(status=Order.Status.CANCELLED)

        response = self.client.post(
            self.change_url(order), data | {"status": ["cancelled"], "_save": ["Save"]}, follow=True
        )

        self.assert_status(order, Order.Status.CANCELLED)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)
        self.assertIn((ERROR, STALE.format(order.pk)), self.notices(response))
        self.assertNotIn(WARNING, [level for level, _ in self.notices(response)])

    def test_a_changelist_row_shipped_after_the_shopper_cancelled_stays_cancelled(self):
        order = self.order()
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        cancel_order(order, None)

        response = self.client.post(
            CHANGELIST, data | {f"{row(data, order)}-status": ["shipped"], "_save": ["Save"]}, follow=True
        )

        self.assert_status(order, Order.Status.CANCELLED)
        self.assertIn((ERROR, STALE.format(order.pk)), self.notices(response))

    def test_a_page_that_does_not_post_the_rendered_status_is_saved_as_before(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        del data["initial-status"]
        pay(payment)

        response = self.client.post(
            self.change_url(order), data | {"status": ["shipped"], "_save": ["Save"]}, follow=True
        )

        self.assert_status(order, Order.Status.SHIPPED)
        self.assertNotIn(ERROR, [level for level, _ in self.notices(response)])

    def test_without_the_rendered_status_cancelling_an_order_already_cancelled_flags_nothing(self):
        order = self.order(Order.Status.CANCELLED)
        # Refunded, and unticked by staff.
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        del data["initial-status"]

        response = self.client.post(self.change_url(order), data | {"_save": ["Save"]}, follow=True)

        self.assert_status(order, Order.Status.CANCELLED)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)
        self.assertNotIn(WARNING, [level for level, _ in self.notices(response)])


class LeavingCancelledTests(OrderStatusTestCase):
    def test_moving_an_order_with_a_flagged_payment_out_of_cancelled_warns_and_keeps_the_flag(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(
            self.change_url(order), data | {"status": ["shipped"], "_save": ["Save"]}, follow=True
        )

        self.assert_status(order, Order.Status.SHIPPED)
        payment.refresh_from_db()
        self.assertTrue(payment.needs_refund)
        self.assertIn((WARNING, STILL_FLAGGED.format(order.pk)), self.notices(response))


class RefusedStatusRecordTests(OrderStatusTestCase):
    """A status save_model refused is not in the order's history, which logs the save as Django logs any that
    changed nothing, and no success message is shown beside the refusal. Whatever else the save changed is
    still recorded."""

    def history(self, order: Order) -> list[str]:
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Order), object_id=str(order.pk)
        ).order_by("pk")
        return [entry.get_change_message() for entry in entries]

    def levels(self, response) -> list[int]:
        return [level for level, _ in self.notices(response)]

    def test_a_stale_change_page_is_not_logged_as_a_status_change(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        pay(payment)

        response = self.client.post(self.change_url(order), data | {"status": ["shipped"], "_save": ["Save"]}, follow=True)

        self.assert_status(order, Order.Status.PAID)
        self.assertEqual(self.history(order), ["No fields changed."])
        self.assertEqual(self.notices(response), [(ERROR, STALE.format(order.pk))])

    def test_a_change_page_refused_pending_for_a_late_payment_is_not_logged_as_a_status_change(self):
        order = self.order(Order.Status.PAID)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        save_form = OrderAdmin.save_form

        def pay_then_save_form(model_admin, request, form, change):
            # After the form was validated, as a webhook would.
            make_payment(order, "cs_late", status=Payment.Status.PAID)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=pay_then_save_form):
            response = self.client.post(
                self.change_url(order), data | {"status": ["pending"], "_continue": ["Save"]}, follow=True
            )

        self.assert_status(order, Order.Status.PAID)
        self.assertEqual(self.history(order), ["No fields changed."])
        self.assertEqual(self.levels(response), [ERROR])

    def test_a_stale_changelist_row_is_not_logged_as_a_status_change_and_the_other_row_is(self):
        a = self.order()
        payment = make_payment(a, "cs_a")
        b = self.order()
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        pay(payment)

        response = self.client.post(
            CHANGELIST,
            data | {f"{row(data, a)}-status": ["shipped"], f"{row(data, b)}-status": ["shipped"], "_save": ["Save"]},
            follow=True,
        )

        self.assert_status(a, Order.Status.PAID)
        self.assert_status(b, Order.Status.SHIPPED)
        self.assertEqual(self.history(a), ["No fields changed."])
        self.assertEqual(self.history(b), ["Changed Status."])
        self.assertEqual(self.notices(response), [(ERROR, STALE.format(a.pk))])

    def test_a_changelist_row_refused_pending_for_a_late_payment_is_not_logged_as_a_status_change(self):
        order = self.order(Order.Status.PAID)
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        save_form = OrderAdmin.save_form

        def pay_then_save_form(model_admin, request, form, change):
            # Between the formset's validation and save_model, as a webhook would.
            make_payment(order, "cs_late", status=Payment.Status.PAID)
            return save_form(model_admin, request, form, change)

        with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=pay_then_save_form):
            response = self.client.post(
                CHANGELIST, data | {f"{row(data, order)}-status": ["pending"], "_save": ["Save"]}, follow=True
            )

        self.assert_status(order, Order.Status.PAID)
        self.assertEqual(self.history(order), ["No fields changed."])
        self.assertEqual(self.levels(response), [ERROR])

    def test_a_refund_cleared_in_the_same_save_is_still_logged(self):
        order = self.order(Order.Status.CANCELLED)
        payment = make_payment(order, "cs_1", status=Payment.Status.PAID, needs_refund=True)
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        del data["payments-0-needs_refund"]
        # Another staff member ships it meanwhile.
        Order.objects.filter(pk=order.pk).update(status=Order.Status.SHIPPED)

        response = self.client.post(self.change_url(order), data | {"status": ["paid"], "_save": ["Save"]}, follow=True)

        self.assert_status(order, Order.Status.SHIPPED)
        payment.refresh_from_db()
        self.assertFalse(payment.needs_refund)
        self.assertEqual(self.history(order), [f"Changed Needs refund for payment “{payment}”."])
        self.assertEqual(self.notices(response), [(ERROR, STALE.format(order.pk))])

    def test_a_status_change_that_is_saved_is_still_logged_and_reported(self):
        order = self.order()
        data = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(self.change_url(order), data | {"status": ["shipped"], "_save": ["Save"]}, follow=True)

        self.assertEqual(self.history(order), ["Changed Status."])
        self.assertEqual(self.levels(response), [SUCCESS])

    def test_with_several_rows_only_the_refused_ones_lose_their_status_entry_and_an_untouched_row_logs_nothing(self):
        a = self.order()
        pay_a = make_payment(a, "cs_a")
        b = self.order()
        c = self.order()
        d = self.order()
        pay_d = make_payment(d, "cs_d")
        data = posted_form(self.client.get(CHANGELIST), "changelist-form")
        pay(pay_a)
        pay(pay_d)

        response = self.client.post(
            CHANGELIST,
            data
            | {
                f"{row(data, a)}-status": ["shipped"],
                f"{row(data, b)}-status": ["shipped"],
                f"{row(data, d)}-status": ["shipped"],
                "_save": ["Save"],
            },
            follow=True,
        )

        self.assert_status(a, Order.Status.PAID)
        self.assert_status(b, Order.Status.SHIPPED)
        self.assert_status(d, Order.Status.PAID)
        self.assertEqual(self.history(a), ["No fields changed."])
        self.assertEqual(self.history(b), ["Changed Status."])
        self.assertEqual(self.history(c), [])
        self.assertEqual(self.history(d), ["No fields changed."])
        self.assertEqual(
            sorted(self.notices(response)), sorted([(ERROR, STALE.format(a.pk)), (ERROR, STALE.format(d.pk))])
        )

    def test_a_refusal_does_not_carry_over_to_the_next_save(self):
        order = self.order()
        payment = make_payment(order, "cs_1")
        data = posted_form(self.client.get(self.change_url(order)), "order_form")
        pay(payment)
        self.client.post(self.change_url(order), data | {"status": ["shipped"], "_save": ["Save"]}, follow=True)
        fresh = posted_form(self.client.get(self.change_url(order)), "order_form")

        response = self.client.post(self.change_url(order), fresh | {"status": ["shipped"], "_save": ["Save"]}, follow=True)

        self.assert_status(order, Order.Status.SHIPPED)
        self.assertEqual(self.history(order), ["No fields changed.", "Changed Status."])
        self.assertEqual(self.levels(response), [SUCCESS])

    def test_deleting_orders_with_the_admin_action_is_still_reported_as_a_success(self):
        order = self.order()

        response = self.client.post(
            CHANGELIST,
            {"action": "delete_selected", "_selected_action": [str(order.pk)], "post": "yes"},
            follow=True,
        )

        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        self.assertEqual(self.levels(response), [SUCCESS])

    def test_deleting_an_order_from_its_change_page_is_still_reported_as_a_success(self):
        order = self.order()

        response = self.client.post(f"{self.change_url(order)[:-len('change/')]}delete/", {"post": "yes"}, follow=True)

        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        self.assertEqual(self.levels(response), [SUCCESS])


FORGED_RENDERED = {
    "the honest value": None,
    "omitted": [],
    "empty": [""],
    "twice, true one first": ["{true}", "{other}"],
    "twice, true one last": ["{other}", "{true}"],
}


class ForgedRenderedStatusTests(OrderStatusTestCase):
    """Whatever the posted copy of the rendered status says, the two rules money depends on hold: a paid order
    with a paid payment never becomes pending, and a cleared refund is never flagged again."""

    def forge(self, data: dict[str, list[str]], key: str, rendered: str, other: str, how: list[str] | None):
        data = dict(data)
        if how is None:
            return data
        if how:
            data[key] = [value.format(true=rendered, other=other) for value in how]
        else:
            del data[key]
        return data

    def test_a_forged_or_missing_rendered_status_cannot_set_a_paid_order_back_to_pending_on_the_change_page(self):
        for label, how in FORGED_RENDERED.items():
            for forged in ("pending", "paid"):
                with self.subTest(label, rendered_as=forged):
                    order = self.order(Order.Status.PAID)
                    make_payment(order, f"cs_{label}_{forged}", status=Payment.Status.PAID)
                    data = posted_form(self.client.get(self.change_url(order)), "order_form")
                    data = self.forge(data, "initial-status", "paid", forged, how)

                    self.client.post(self.change_url(order), data | {"status": ["pending"], "_save": ["Save"]})

                    self.assert_status(order, Order.Status.PAID)

    def test_a_forged_or_missing_rendered_status_cannot_set_a_paid_order_back_to_pending_on_the_changelist(self):
        for label, how in FORGED_RENDERED.items():
            with self.subTest(label):
                order = self.order(Order.Status.PAID)
                make_payment(order, f"cs_{label}", status=Payment.Status.PAID)
                data = posted_form(self.client.get(CHANGELIST), "changelist-form")
                prefix = row(data, order)
                data = self.forge(data, f"initial-{prefix}-status", "paid", "pending", how)

                self.client.post(CHANGELIST, data | {f"{prefix}-status": ["pending"], "_save": ["Save"]})

                self.assert_status(order, Order.Status.PAID)

    def test_a_forged_or_missing_rendered_status_cannot_flag_a_cleared_refund_again_on_the_change_page(self):
        for label, how in FORGED_RENDERED.items():
            for forged in ("paid", "cancelled"):
                with self.subTest(label, rendered_as=forged):
                    order = self.order(Order.Status.CANCELLED)
                    # Refunded in PayMongo, and unticked by staff.
                    payment = make_payment(order, f"cs_{label}_{forged}", status=Payment.Status.PAID)
                    data = posted_form(self.client.get(self.change_url(order)), "order_form")
                    data = self.forge(data, "initial-status", "cancelled", forged, how)

                    self.client.post(self.change_url(order), data | {"status": ["cancelled"], "_save": ["Save"]})

                    self.assert_status(order, Order.Status.CANCELLED)
                    payment.refresh_from_db()
                    self.assertFalse(payment.needs_refund)

    def test_a_forged_or_missing_rendered_status_cannot_flag_a_cleared_refund_again_on_the_changelist(self):
        for label, how in FORGED_RENDERED.items():
            for forged in ("paid", "cancelled"):
                with self.subTest(label, rendered_as=forged):
                    order = self.order(Order.Status.CANCELLED)
                    payment = make_payment(order, f"cs_{label}_{forged}", status=Payment.Status.PAID)
                    data = posted_form(self.client.get(CHANGELIST), "changelist-form")
                    prefix = row(data, order)
                    data = self.forge(data, f"initial-{prefix}-status", "cancelled", forged, how)

                    self.client.post(CHANGELIST, data | {f"{prefix}-status": ["cancelled"], "_save": ["Save"]})

                    self.assert_status(order, Order.Status.CANCELLED)
                    payment.refresh_from_db()
                    self.assertFalse(payment.needs_refund)

    def test_a_cancel_after_a_late_payment_never_leaves_a_paid_payment_unflagged_on_a_cancelled_order(self):
        save_form = OrderAdmin.save_form
        for label, how in FORGED_RENDERED.items():
            for forged in ("pending", "paid"):
                with self.subTest(label, rendered_as=forged):
                    order = self.order()
                    payment = make_payment(order, f"cs_{label}_{forged}")
                    data = posted_form(self.client.get(self.change_url(order)), "order_form")
                    data = self.forge(data, "initial-status", "pending", forged, how)

                    def pay_then_save_form(model_admin, request, form, change):
                        # After the form was validated, as a webhook would.
                        pay(payment)
                        return save_form(model_admin, request, form, change)

                    with patch.object(OrderAdmin, "save_form", autospec=True, side_effect=pay_then_save_form):
                        self.client.post(self.change_url(order), data | {"status": ["cancelled"], "_save": ["Save"]})

                    order.refresh_from_db()
                    payment.refresh_from_db()
                    self.assertEqual(payment.status, Payment.Status.PAID)
                    if order.status == Order.Status.CANCELLED:
                        self.assertTrue(payment.needs_refund)
                    else:
                        self.assertEqual(order.status, Order.Status.PAID)
