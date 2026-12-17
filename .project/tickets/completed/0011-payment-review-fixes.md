# 0011: Fix the payment bugs found reviewing PR #10, and the cart minimum

Filed 2026-12-15.

## What the user asked for

After merging PR #10 (ticket 0007, PayMongo hosted checkout) the user asked for a review before starting 0009 and
0010. The review found three payment bugs in shop-api and one place where shop-web departs from the plan. The user
asked for them to be fixed as their own ticket, ahead of 0009 and 0010, and decided: "minimum only while payment is
on".

Review reports: `.agent-work/0007-payment-sandbox/review-pr10-api.md` and `review-pr10-web.md` (local, not tracked).
Each finding there has the reproduction and a suggested fix direction.

## To fix

1. **API CR-1 (High).** `cancel_order` (`shop-api/store/services.py`) decides on `Order.status` alone, never on
   whether the order has a paid `Payment`. Staff saving a stale order changelist in `/admin/`
   (`OrderAdmin.list_editable = ["status"]`, older than 0007) can put a paid order back to `pending`. The expiry job
   then cancels it and returns its stock, and the payment stays `paid` with `needs_refund=False`, so nobody is told to
   refund. Cancelling an order that holds a paid payment must not happen silently. The planner decides whether the
   fix lives in `cancel_order`, in the changelist, or both.
2. **API CR-2 (Medium).** `PaymentInlineForm` (`shop-api/store/admin.py`) disables the `needs_refund` checkbox from
   the flag's value when the form is built. A late payment that sets the flag while staff have the order page open is
   cleared when they press Save. Staff may clear the flag deliberately, but a Save must never clear it unseen.
3. **API CR-3 (Medium).** A Pay pressed while a Cancel is in flight can leave an open, payable checkout session on the
   cancelled order. `cancel_order` lists and expires open sessions before taking the order lock and does not look
   again under it. The same gap applies to `expire_unpaid_orders`.
4. **Web CR-2, decided.** The ₱20.00 minimum (`MIN_PAYABLE_AMOUNT`) applies only while payment is on, as plan flag F2
   says and as shop-api already enforces. shop-web currently disables Place order under the minimum even with payment
   off (`shop-web/storefront/views/shop.py`, `cart.html`), and it has no way to know whether payment is on. It needs
   one, from the API or from its own settings.

## Low findings, to fold in if they touch the same code

- API CR-4: `expire_unpaid_orders` lacks the `--hours` option the 0007 plan asked for. Add it, or record why not (an
  override could cancel orders `start_payment` still accepts, since `Order.pay_by` reads the setting).
- API CR-5, CR-6: untyped `now=None` on `expire_unpaid_orders`, and untyped admin filter and display methods.
- Web CR-1: `money()` in `shop_format.py` raises on values from 1e26 up instead of passing them through. Latent.
- Web CR-4 to CR-6: the login redirect built in four places, a duplicated session-expired block in `order_cancel` and
  `order_pay`, and `see_other` that can be one line.

## Why before 0009 and 0010

0010's payments report trusts `needs_refund`, which CR-1 and CR-2 make unreliable. 0009 changes the minimum to SGD,
which is easier once the minimum's on/off rule is settled in one place.

## Decided at the plan gate (2026-12-16)

The user accepted all five of the plan's recommendations:

1. CR-1: the changelist saves only the fields staff actually changed. The admin refuses `pending` for an order that
   holds a paid payment. `cancel_order` refuses such an order, and the expiry job reports it.
2. When staff set a paid order to Cancelled in admin, its payment is flagged `needs_refund` automatically.
3. shop-web learns whether payment is on, and the minimum, from a new `GET /api/payments/terms/`. shop-web's own
   `MIN_PAYABLE_AMOUNT` is deleted.
4. No `--hours` option on `expire_unpaid_orders`.
5. The cart's PayMongo line is hidden while payment is off.

## Added 2026-12-16, after the step security reviews

- The user folded the S2 security review's follow-up into this ticket, as plan step S9. A status change saved from a
  stale admin page is refused, so a staff edit can no longer overwrite a concurrent payment or cancel. That also stops
  a stale Cancel from re-flagging a refund someone already cleared. Moving a flagged order out of Cancelled shows a
  warning.
- The two pre-existing bugs from the S1 security review are ticketed separately: 0012 (a pending order holding a paid
  payment can be paid again) and 0013 (stock returned twice when staff move a cancelled order back to pending).

## Delivered (2026-12-16)

Branch `fix/0011-payment-review-fixes`, PR #11. Merge gate passed: shop-api 662 OK, shop-web 379 OK. Security review of
every security-sensitive step (S1, S2, S4, S9): all cleared, S1, S2 and S9 with notes. Code review (on request):
approved after one correction round, every step cleared.

What changed:

- **Cancelling a paid order (CR-1).** `cancel_order` (`shop-api/store/services.py`) refuses a pending order that holds a
  paid payment, with a 400 ("This order has been paid and can't be cancelled.", `OrderHoldsPayment`). The expiry job
  (`expire_unpaid_orders.py`) reports such an order as an `error:` line and exits non-zero, leaving it alone.
- **The admin (CR-1, CR-2, plus the S2 security review).** In `shop-api/store/admin.py`:
  - A status staff didn't change is never saved. A paid order can't be set back to pending.
  - A status change made from a page whose order changed since it loaded is refused ("Order #N changed while you were
    editing it…").
  - Cancelling a paid order flags its payment `needs_refund`. Moving a flagged order out of Cancelled warns.
  - `needs_refund` is cleared only when staff saw it ticked and unticked it.
- **Pay during Cancel (CR-3).** Under the order lock, `cancel_order` re-reads the open checkout sessions and closes them
  after commit. A session paid in that gap is flagged for refund.
- **The minimum (Web CR-2).** The ₱20.00 minimum applies only while payment is on. shop-api's `minimum_order_total()`
  is the one rule. New public `GET /api/payments/terms/` (`{enabled, currency, minimum_total}`). shop-web reads it
  through `storefront/payment_terms.py`, cached for `CMS_CACHE_SECONDS`, falling back to "no minimum" on an API error.
  shop-web's `MIN_PAYABLE_AMOUNT` is gone. The cart hides the minimum hint and the PayMongo line while payment is off.
- **Smaller fixes.** `money` no longer raises on huge values. One `login_redirect` helper and one `session_expired`
  helper in shop-web. Typing on the expiry job and admin methods. The shop-api README is updated.

Decisions the diff doesn't explain:

- No `--hours` on `expire_unpaid_orders`: `Order.pay_by` and Pay now read the same `UNPAID_ORDER_HOURS`, so an override
  could cancel orders Pay still accepts.
- The admin's stale-page check compares the status the page showed (posted as Django's hidden initial value) with the
  locked database status. A page that posts no such value, which means one served before this change, falls back to
  the older checks. Once pages that old are gone (two weeks at most), refusing those saves is worth doing. That is
  recorded in 0013.
- shop-web treats an unreachable terms endpoint as "payment on, no minimum". That is safe because shop-api still
  enforces the minimum on `POST /api/orders/`.
- 0010's report should read Payment rows, not the admin history.
- Split off: 0012 (a pending order holding a paid payment can be paid again) and 0013 (stock returned twice on
  un-cancel).

### Code-review correction round 1 (2026-12-16)

- CR-1: with payment off, an order under ₱20.00 got "Orders under ₱20.00 can't be paid online." when the shop tried to
  start payment. `start_payment` now checks for a gateway before the minimum, so the shopper gets the same "payments
  aren't set up" answer as for any order. The rule is kept by the order of those checks, not by
  `minimum_order_total()`, because `start_payment` is handed its gateway and shouldn't also read settings.
- CR-2: a refused admin status change no longer logs "Changed Status." or shows a success message. On the changelist,
  when any row is refused, the success message for the whole save is dropped (the saved rows are still logged). A
  corrected "N saved" count would be a small follow-up if staff miss it.
- CR-3: "the order holds a paid payment" is one function, `holds_paid_payment` in `services.py`, used by
  `cancel_order` and the admin.
