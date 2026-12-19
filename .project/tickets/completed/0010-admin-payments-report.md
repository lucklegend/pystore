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

## Delivered (2026-12-19)

- **Payments list** (`shop-api/store/payment_admin.py`, `payment_report.py`, `templates/admin/store/payment/`): Store →
  Payments in `/admin/` lists every checkout session, with filters by status, method, mode, paid date, refund and
  "Pending, already paid", a paid-date drill-down, and search by order number, `pay_` or `cs_` id. Totals cover the
  filtered list, one row per mode and currency: received, refunded, awaiting refund, net. Payments are read-only.
- **Recording refunds** (`payments.py` `mark_refunded`, `refund_action.py`, migration `0005_payment_refunded_at`): the
  "Mark selected payments as refunded" action, behind a confirmation page, sets `Payment.refunded_at`, clears
  `needs_refund` and writes a history entry. It can't be undone in the admin.
- **A refunded payment no longer counts as paid:** `holds_paid_payment` ignores it, so it doesn't block Pay, cancelling,
  expiry or setting a paid order back to pending. This settles the 0012 note above.
- **Shoppers** see "PayMongo reference: pay_…" on the order page, and the refund date once refunded (`serializers.py`,
  shop-web `storefront/views/shop.py`, `_order_payment.html`).
- **shop-api runs on Manila time** (`TIME_ZONE`), so the report's days match the shop's. The database still stores UTC.
- **Login fix** (`accounts/signals.py`): signing in over another user's session gave a 500. Older than this ticket;
  its tests exposed it.
- **shop-api README:** recording a refund, and the Payments list.
- Tests: `test_admin_payment_report.py`, `test_payment_report.py`, `test_refund_action.py`,
  `test_migration_payment_refund.py`, and additions to the existing payment, order-status, expiry, login and shop-web
  tests. At the merge gate: shop-api 787 OK, shop-web 395 OK.

Decisions the diff doesn't explain:

- The user chose that every active staff user and superuser sees the report and can record refunds, with no permission
  to grant. That includes staff who only work in the CMS. The order API shows staff the same references.
- Test-mode payments are listed and totalled on their own row, never hidden or added to live money.
- A plain number in the search finds only that order (the user, 2026-12-19). PayMongo ids are full of digits, so matching
  them too listed unrelated payments.
- The list accepts only the lookups in `LIST_LOOKUPS`. A new filter's parameter has to be added there.
- CSV export and PayMongo's fee and net amounts were left out.
- Rolling back migration 0005 drops the recorded refund dates. The admin history entries remain.

Reviews:

- Security review ran on S1, S2, S4 and S8, and on the login fix: each cleared with notes. S2's two low findings (a hidden
  checkout link could be guessed, and the server tied up, through list lookups) were fixed with `LIST_LOOKUPS`, and the
  fix was not sent back for review.
- Left as is: a malformed selection in the refund action gives staff a 500 and writes nothing; `LoginSession` rows
  outlive ended sessions (older than this ticket).
- The lock order between a refund and a late payment was checked by reading, not by a concurrent test.

### Code-review correction round 1 (2026-12-19)

The code review of PR #13 had two findings. Both were fixed, each with tests seen failing first. The fixes were not
re-reviewed.

- CR-1: a cancelled order whose payment was refunded could be set back to pending, and a second cancel returned its stock
  again (0013's bug). The order admin now refuses Cancelled → Pending for every order, checked again under the order's
  lock. Staff can't undo a mistaken cancel that way: the shopper orders again. What remains is in 0013.
- CR-2: a payment staff had confirmed as refunded was skipped, with a wrong message, if it stopped matching the list's
  filter while the confirmation page was open. The confirmed ids are now marked directly, not through the filtered list.

shop-api 793 OK, shop-web 395 OK after the fixes.

### Code-review correction round 2 (2026-12-19)

A second review of PR #13 had two findings. Both were reproduced and fixed. The fixes were not re-reviewed.

- CR-3: a confirmed refund was lost with no message when the list had shrunk and the page number in the confirmation's
  address no longer existed, because Django redirects before it runs the action. The confirmation now posts to the list
  without its page number, filters kept.
- CR-4: a shipped order could go back to pending once its payment was marked refunded, and a cancel then returned stock
  that had left. The order admin now refuses Shipped → Pending for every order, as it does Cancelled → Pending. Staff
  can't undo an order marked Shipped by mistake that way.

shop-api 798 OK, shop-web 395 OK after the fixes.

### Code-review correction round 3 (2026-12-19)

A third review of PR #13 had two findings with one cause: nothing recorded where an order's stock was. Fixed together, and
0013 with them. The fix was not re-reviewed.

- CR-5: Cancelled or Shipped → Paid → Pending got around the refusals, and a cancel then returned stock wrongly.
- CR-6: a cancel by staff in the admin never returned stock, and the refund action tells staff to cancel.
- `Order.stock_state` (held, returned, shipped; migration `0006_order_stock_state`) now records it, and
  `services.move_stock` is the only code that moves stock for a status change. `test_order_stock.py` runs every
  three-step sequence of staff status changes.

shop-api 808 OK, shop-web 395 OK after the fix.
