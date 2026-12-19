# 0013: Stock comes back twice when staff move a cancelled order back to pending

Filed 2026-12-16.

## What the user asked for

While working on 0011, the security review of step S1 found this older bug, which predates 0011. The user asked for it to
be ticketed separately rather than folded into 0011.

## The bug

1. A shopper cancels an order, and `cancel_order` returns its stock.
2. Staff set the order back to `pending` in `/admin/`. No stock is taken back, because admin status changes don't move
   stock.
3. The shopper or the expiry job cancels it again, and the stock is returned a second time.

The inventory ends up overstated by the order's quantities. It needs a staff action to start. 0011's admin guard against
going back to pending covers only orders that hold a paid payment, so an unpaid cancelled order can still be moved
back.

Source: `.agent-work/0011-payment-review-fixes/security-review-S1.md`, note N-5 (local, not tracked). 0011's plan
already records, under Out of scope, that admin status changes don't move stock.

## Open

- Refuse moving a cancelled order back to pending (or to any status) in the admin, or take the stock back when staff
  un-cancel it.

## Related, from 0011's S9 security review (note N-1)

0011's admin refuses a status change made on a stale page by comparing the status the page showed with the one in the
database. A page that doesn't post its rendered status (any admin page opened before 0011 deployed) falls back to the
older checks. The review's probe showed such a page can set a shopper-cancelled order back to `pending` after its stock
was already returned, which is this ticket's bug. Once pre-0011 pages have expired (Django's default session age is two
weeks), consider refusing a save that posts no rendered status.

## Fixed in 0010 (2026-12-19)

0010's code review (CR-1) found that recording a refund made this bug easier to reach: a refunded payment no longer counts
as paid, so it stopped blocking the move back to `pending`. The user chose to refuse Cancelled → Pending in the admin,
for every cancelled order, refunded or not. That closes the steps under "The bug", and the stale page described above.

The third review of PR #13 found the ways around that refusal, and the user asked for them to be fixed there:

- Each order records whether its stock is held, returned or shipped (`Order.stock_state`, migration
  `0006_order_stock_state`). `services.move_stock` moves stock on every status change, in the admin, the shopper's cancel
  and the expiry job. So stock is returned once at most, and never after shipping.
- A cancel by staff in the admin now returns the stock. Before, it didn't.
- Setting a cancelled order to Paid or Shipped takes the stock again, and is refused if there isn't enough.
- An order that was shipped by mistake and then cancelled doesn't get its stock back by itself. The admin warns staff to
  add it by hand.

Decisions the diff doesn't explain:

- Existing cancelled orders are recorded as returned, though staff cancels before this didn't return stock. Nothing tells
  the two apart, and this choice can't return stock twice. Past stock counts are not corrected.
- Cancelled or Shipped → Pending stays refused, as the user chose, though the stock would now be right either way.

Not covered: deleting an item from an order in the admin doesn't return its stock. That is older than this ticket.
