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
