# 0012: A pending order that already holds a paid payment can be paid a second time

Filed 2026-12-16.

## What the user asked for

While working on 0011, the security review of step S1 found this older bug, which predates 0011. The user asked for it to
be ticketed separately rather than folded into 0011.

## The bug

`start_payment` (`shop-api/store/payments.py`, around lines 87-160) doesn't refuse an order that is still `pending`
but already holds a `paid` Payment. A second checkout session can be started and paid. That second payment goes
through `mark_paid` while the order is `pending`, so the order becomes `paid` and the second payment gets
`needs_refund=False`. The shopper has paid twice, and nothing tells staff to refund one payment.

How an order reaches that state: an order whose payment landed while it was being changed in the admin, or an order
`cancel_order` refused because it holds a paid payment (0011 S1). 0011 S2 and S9 close the admin route into it, but
0011 S1 leaves such orders pending rather than cancelling them, so the state now lasts longer.

Source: `.agent-work/0011-payment-review-fixes/security-review-S1.md`, note N-4 (local, not tracked).

## Related

- 0010's payments report should list pending orders holding a paid payment, so staff can find any already in this
  state.

## Delivered (2026-12-17)

Branch `fix/0012-paid-pending-order-paid-again`, stacked on `fix/0011-payment-review-fixes` (PR #11).

- **Pay is refused.** `start_payment` (`shop-api/store/payments.py`) answers 400 "This order has already been paid."
  for a pending order that holds a paid payment. The check runs right after the not-pending check and before
  `pay_by`, the gateway check and the minimum, so no gateway call is made. It runs again under the order lock in the
  final transaction. If a paid payment appeared meanwhile, the session just created is recorded, closed after the
  transaction, and the same 400 is returned, so no checkout URL is handed out for such an order.
- **A second payment that still lands is flagged.** `mark_paid` marks the order paid only when it is pending and
  holds no other paid payment, read under the order lock before the payment being recorded is saved. Otherwise the
  payment gets `needs_refund` and the order stays pending for staff, as the user chose at the plan gate. This covers
  the webhook, the return check and the expiry job, which all reach `mark_paid` through `record_session`.
- **shop-web** (`storefront/views/shop.py`, `_order_payment.html`, `order_detail.html`): for a pending order whose
  payment is paid, Pay and Cancel are hidden. The order page says "We've received your payment. We're checking this
  order and will update it soon.", and the return page flashes the matching message. That message also wins over
  `?from=cancel` and over a past `pay_by`.
- **shop-api README:** "Refunds are manual" covers the new case.
- Tests: `test_payments.py` (`PendingOrderHoldingAPaidPaymentTests` and one method in
  `NoGatewayCallInsideATransactionTests`), `test_views_payments.py`, `test_expire_unpaid_orders.py`, and shop-web
  `test_views_payment.py` / `test_views_shop.py`. At the merge gate: shop-api 674 OK, shop-web 384 OK.

Decisions the diff doesn't explain:

- `holds_paid_payment` moved from `services.py` to `payments.py` unchanged. `services.py` already imports from
  `payments.py`, so the other direction would be a cycle. There is still one definition (0011 CR-3).
- The order stays pending rather than becoming paid when a second payment lands, so shipping waits for staff in a
  state that only older data or a direct database edit can create since 0011.
- Security review of S1: cleared with notes, none acted on.
  - N-1: `start_payment`'s session loop still answers "Only pending orders can be paid." when it finds a session
    already paid on such an order. Only a database edit landing mid-request reaches it, and the payment is flagged.
    The wording is the only defect.
  - N-2: a flagged payment leaves the order's other open sessions open, so a further payment on one is flagged, not
    prevented. Pay no longer hands out an existing session's URL for such an order.
  - N-3: `holds_paid_payment` counts test-mode payments too (unchanged behaviour). It fails safe.
- The safety argument relies on `mark_paid` staying the only writer of paid status, under the order lock.
- No code review ran on this branch.

### Code-review correction round 1 (2026-12-17)

The code review of PR #12 approved the branch, with two low-severity findings. Both were fixed and re-reviewed (S1–S4
cleared).

- CR-1: the README's "Refunds are manual" paragraph said "before this check existed" without naming a check, and left
  "find them" pointing at nothing. It now says the payment is flagged `needs_refund` and the filter finds "the orders
  with flagged payments".
- CR-2: shop-web's "the order's payment is paid" test was written three times in `storefront/views/shop.py`. It is now
  one helper, `holds_paid_payment(order)`. It shares its name with shop-api's function on purpose: the API's order
  serializer shows the paid payment whenever one exists, so the two answer the same question.
- The reviewer suspected a refunded payment would still count as paid, because a payment has no refunded status. That
  went to 0010, which owns how refunds are recorded.

shop-web 384 OK after the fix. shop-api changed only in its README.
