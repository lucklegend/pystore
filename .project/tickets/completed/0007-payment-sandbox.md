# 0007: Pay for an order through a sandbox payment method

Filed 2026-12-09.

## What the user asked for

"We should add payment. Can we do a sandbox for payment method, that can do payment method?" Shoppers should be
able to pay for an order, starting against a sandbox so no real money moves.

## What exists today

- `Order.status` already has `pending`, `paid`, `shipped` and `cancelled` (`shop-api/store/models.py`). Checkout
  (`POST /api/orders/`) creates a `pending` order and reserves stock. Nothing moves an order to `paid` except staff
  changing the status in `/admin/`.
- A pending order can be cancelled by its owner or staff, and the stock goes back (`POST /api/orders/<id>/cancel/`).
- Prices are `DecimalField(max_digits=10, decimal_places=2)` with no currency recorded. Addresses use PH and SG.
- The storefront (`shop-web`) has no database. It talks to shop-api over REST, and checkout lives in
  `storefront/views/shop.py`.
- `shop-web/static/img/payments/` holds logos for Visa, Mastercard, GCash, Maya, Alipay and Payoneer, used only on
  the CMS home page (`home/templates/home/home_page.html`).
- No payment library is in either app's `requirements.txt`.

## Decided by the user (2026-12-09)

- **Sandbox:** PayMongo test mode. The same code should take real payments later by swapping test keys for live
  ones. The user supplies the test keys; they stay out of the repository.
- **Methods:** cards, GCash and Maya.
- **When:** at checkout. Placing an order goes straight to payment. If payment fails or is abandoned, the order
  stays `pending` and the shopper can pay it later from the orders page.

## Decided by the user (2026-12-12), answering the plan's open questions

- **Currency:** every price in the shop is PHP and shows as `₱`. SG shoppers pay in PHP by card.
  Showing or charging SGD by country is deferred to ticket 0009 (`for_planning`).
- **Deadline to pay:** 24 hours. An order still unpaid after that is cancelled and its stock goes back.
- **PayMongo facts:** the user will paste PayMongo's Checkout and webhook docs. Nobody fetches
  `developers.paymongo.com` by any route. The plan's unverified facts are checked against the pasted docs.

- **Design flags:** all eight recommendations in `design.md` accepted. Times show in Manila time; orders under ₱20.00
  can't be placed; the API refuses payment past the 24 hours; leaving PayMongo without paying gets its own wording;
  Place order can't be pressed twice; refunds stay manual from the PayMongo dashboard, watched through the admin's
  needs-refund filter. The home page's old payment logos and the product form's peso label are out of scope.

## Still open, for the planner to propose

- **Currency.** No currency is stored. PayMongo charges in PHP; what happens to SG orders?
- **Abandoned orders.** What happens to the reserved stock of an order that is never paid?
- **Refunds.** Should cancelling a paid order refund it, or is that out of scope for this ticket?

## Where it touches

- shop-api: `store/models.py` (a payment record, the currency), `store/services.py`, `store/views.py`,
  `store/urls.py`, a webhook or callback endpoint, settings for the keys, and a migration.
- shop-web: checkout and orders in `storefront/views/shop.py`, `storefront/api.py`, templates for paying and the
  result.
- Security-sensitive: payment callbacks must be verified (signature or server-side lookup), never trusted from the
  browser, and the keys must stay out of the repository.

## Delivered (closed 2026-12-15)

Shoppers pay for an order through PayMongo hosted checkout (cards, GCash, Maya), test mode with an `sk_test_` key and
live with an `sk_live_` key, no other change. Placing an order makes it `pending` with stock held and goes straight to
PayMongo. A failed or abandoned payment leaves it pending and payable from the orders page for `UNPAID_ORDER_HOURS`
(24); then `manage.py expire_unpaid_orders` cancels it and returns the stock. A verified webhook or a server-side
session lookup marks it `paid`, never the browser. All prices are PHP (₱); SGD is ticket 0009.

Where it landed:
- shop-api: `store/paymongo.py` (every PayMongo-specific fact), `store/payments.py` (start, check, cancel, mark paid),
  `store/payment_views.py` (webhook), pay/check routes on `OrderViewSet` in `store/views.py`, `store/admin.py`
  (Payment inline, needs-refund and mode filters), `expire_unpaid_orders`, `config/settings.py`, `config/runner.py`.
- shop-web: checkout, pay and return views in `storefront/views/shop.py`, `storefront/api.py`, templates.

Decisions the diff doesn't explain:
- Keys come from the environment, else `shop-api/.env`. A variable set in the environment wins even when empty, so
  `PAYMONGO_SECRET_KEY=` turns payment off. The test runner turns payment off whatever either holds.
- With `DJANGO_DEBUG=0` a test key is refused unless `PAYMONGO_ALLOW_TEST_MODE=1` (SEC-1).
- Each Payment records its mode. Under a test key, unpaid live rows are out of reach: check, cancel and the expiry job
  leave such orders pending rather than guess (`live_out_of_reach`).
- One open session per order: a double press gets the saved checkout URL back; a lost race closes the extra session;
  a second paid session or a payment on a cancelled order sets `needs_refund`. Refunds are manual from the PayMongo
  dashboard; staff clear the flag in the admin.
- The expiry job checks PayMongo before cancelling and exits non-zero when a run with no key leaves orders pending.
- One 4 s PayMongo budget per request (connect capped at 1 s).

Verified against the real PayMongo sandbox: create, retrieve, expire; a paid GCash and a paid card checkout. Not
verified live: Maya, webhook delivery, PayMongo's own minimum amount (it accepted a ₱1.00 session; the shop's
floor is ₱20.00). Merge gate 2026-12-15: shop-api 608 OK, shop-web 365 OK. Admin payments report: ticket 0010.
