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

## Related, from 0010 (2026-12-19)

0010 lets staff record a refund, and a refunded payment no longer counts as paid. So a cancelled order whose payment was
refunded can now be set back to `pending` too, where the paid-payment guard stopped it before. Cancelling or expiring it
again returns its stock a second time.
