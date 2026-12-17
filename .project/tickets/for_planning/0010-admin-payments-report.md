# 0010: A payments report for staff, and the payment reference for shoppers

Filed 2026-12-14.

## What the user asked for

After paying test orders through PayMongo (ticket 0007): "in admin account.. we are not showing a report for paid
transaction and what would be the reference number for the completed transaction".

## What exists (once 0007 lands)

- `store.Payment`, one row per PayMongo checkout session: order, provider, mode (test/live), session_id, amount,
  currency, status (open/paid/expired), method (card/gcash/paymaya), provider_payment_id (`pay_…`), needs_refund,
  created_at, paid_at.
- `/admin/` has no Payment page. Payments show only as a read-only inline on an order. Orders can be filtered by
  status, payment mode and needs refund. There is no list of all payments, no search by `pay_` id, no totals, no export.
- The shop sends PayMongo `reference_number` = the order id and `description` = "Order #<id>", so a payment is
  findable in PayMongo's dashboard by order number. PayMongo's own transaction id is the `pay_…` id.
- The shopper's order page says "Paid by card on <date>." and shows no reference. PayMongo emails its own receipt.
- PayMongo reports a fee and net amount per payment (sandbox: ₱103.00 card, fee ₱18.61; ₱32.00 GCash, fee ₱0.80).
  The shop stores neither.

## Asked for, to be shaped by the planner

- A payments list for staff: every payment, filters by status, method, mode and date, search by order number or
  `pay_` id, totals for the filtered set.
- Possibly a CSV export.
- Possibly fee and net amount, which would mean storing them from PayMongo.
- The transaction reference shown to the shopper on their order page (which one: order number, `pay_` id, or both).

## Open

- Who sees the report: superusers only, or a staff group.
- Whether test-mode payments are excluded from totals by default.
- Whether totals are per day/month or just for the filtered list.

## Added later, from 0011 and 0012

- **The report reads `Payment` rows, not the admin's change history** (0011).
- **List pending orders that hold a paid payment** (0012). Since 0012, Pay is refused for such an order and any
  further payment is flagged `needs_refund`. The order stays pending until staff resolve it, so staff need a way to
  find these orders.
- **A refunded payment still counts as paid** (0012 code review, 2026-12-17). A payment has no "refunded" status;
  `needs_refund` only marks one waiting for a refund. Unticking `needs_refund` after refunding in the PayMongo
  dashboard leaves the payment `paid`. Consequences:
  - The report would count refunded money as received, unless refunds are recorded somewhere.
  - `holds_paid_payment` counts a refunded payment too. Take an order cancelled and refunded before 0011, then put back
    to pending: Pay is refused with "This order has already been paid." The shop-web order page says "We've received
    your payment". Before 0012, that shopper could have paid again. Staff can resolve it by setting the order's status
    by hand.

  The planner should decide whether to add a refunded state, or a refunded-at/amount on `Payment`, and whether
  `holds_paid_payment` should then ignore refunded payments.
