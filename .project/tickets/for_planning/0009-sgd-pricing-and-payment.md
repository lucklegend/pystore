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
