# 0009: Show and charge SGD for Singapore shoppers

Filed 2026-12-12.

## What the user asked for

"Can we determine what currency available? Base on the country?" Ticket 0007 settled on PHP only for now. This
ticket is the later step: Singapore shoppers see prices in SGD and pay in SGD.

## What exists (or will, once 0007 lands)

- Every price is PHP and shows as `₱` through a `money` filter in shop-web (0007). `SHOP_CURRENCY = "PHP"` in
  shop-api is copied onto each Payment.
- Prices are `DecimalField(max_digits=10, decimal_places=2)` with no currency of their own. Orders record none.
- PayMongo (0007's provider) charges in PHP only, as far as is known. GCash and Maya are Philippine wallets.
- Addresses use PH and SG. The shop learns the shopper's country only from the delivery address at checkout.
- 0007 keeps every PayMongo call in `store/paymongo.py` and passes a gateway in, so a second provider is meant to
  slot in beside it.

## Decided by the user (2026-12-12)

- Not now. PHP only in 0007. Approximate S$ prices next to the ₱ price (display only, still charging PHP) were
  offered and turned down.

## Decided by the user (2026-12-24), answering the plan's open questions

- Planning resumed on the user's word. The 2026-12-12 "not now" no longer holds. The turned-down display-only S$
  prices are still out.
- **Provider:** SGD is added as a new option alongside PayMongo, never in its place ("do not remove the PayMongo").
  PayMongo keeps every PHP order exactly as it works today. HitPay charges SGD (cards, plus PayNow if the account
  allows it). Whether the
  shop's HitPay account can charge SGD and offer PayNow is unconfirmed. Such facts stay marked "Unverified" in code,
  and live keys wait on checking them.
- **Prices:** a stored SGD price per product, set by staff. A product without one can't be bought for SGD, and shows
  "Not available in Singapore".
- **Choosing the currency:** a "Shipping to" picker (Philippines/Singapore, default ₱) for browsing. At checkout the
  delivery address decides, and the cart shows any switch before the order is placed.
- **Other countries:** addresses keep accepting any country. Everything but Singapore pays in PHP.
- Taken as the plan's defaults and not asked separately: orders record their currency (existing ones are PHP), the
  admin shows each currency on its own and never converts, and a per-currency online minimum.

## Decided by the user (2026-12-25), at the gate

The user accepted all four recommendations and gave the go-ahead to build.

- **SGD stays off until HitPay is set up.** Until then there is no picker, and Singapore addresses keep paying in PHP.
  Staff can fill in SGD prices meanwhile.
- **Checkout stops when the total changed.** If the currency or total differs from what the shopper saw, no order is
  made and the cart shows the new total. This covers PHP too, where such an order used to go through at the new price.
- **Home page payment methods:** with Singapore chosen, cards only. The Philippine view stays as it is.
- **Admin label:** "PayMongo reference" becomes "Provider reference". Shoppers still see "PayMongo reference".

## Decided by the user (2026-12-26)

- **Cancelling while HitPay is off or can't be reached is blocked** when the order has an open HitPay request, for
  shoppers, the API and the expiry job. PayMongo orders cancel as before. Staff can still cancel in `/admin/`, with the
  existing warning.
- **No wait after Pay now.** A shopper can cancel straight away, and money that arrives late is flagged for refund.

## Open, for the planner to propose

- **Provider.** A second provider that charges SGD, for example Stripe or HitPay. Which methods SG shoppers get
  (cards, PayNow, others).
- **Prices.** A stored SGD price per product, or a conversion from PHP at checkout. If converted, the rate source,
  how often it updates, and rounding.
- **Choosing the currency.** By delivery address at checkout, by the visitor's location, or a picker. What a
  shopper sees on product and cart pages before the country is known.
- **Records.** Orders and payments record the currency they were charged in. Existing orders are PHP.
- **Admin and reporting.** Totals across two currencies in `/admin/`.

## Where it touches

- shop-api: `store/models.py` (currency on Order, possibly prices per currency), a second gateway module beside
  `store/paymongo.py`, its webhook, settings for its keys, a migration.
- shop-web: the `money` filter and every price display, checkout, and the order page's payment card.
- Security-sensitive: a second webhook endpoint and a second set of keys.

Depends on 0007.
