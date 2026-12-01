# 0002 — Delivery address required to place an order

Filed 2026-11-26. Branch: `feature-checkout`.

## What the user asked for

On the cart page (http://127.0.0.1:8080/shop/cart/):

1. A delivery address setting, so a user can set up where their orders are shipped. Pre-fill it from
   the account details shop-api already holds (name, email) where they exist.
2. The Place Order button is disabled, or leads to adding an address, until the user has a delivery
   address. This is an online store, so every order needs somewhere to ship to.

Proposed by Claude when filing, to confirm at planning:

3. shop-api enforces it as well: placing an order without a delivery address is rejected, whatever
   client sends it.
4. Each order stores a copy of the address it ships to, so editing the saved address later doesn't
   change past orders. The order detail page shows it.

## Where it touches

- shop-api owns the data: `store/` (`Order`, `place_order` in `services.py`, `OrderCreateSerializer`,
  `OrderViewSet`), `accounts/` (user, `/api/auth/me/`).
- shop-web renders it over REST: `storefront/api.py` (`ShopApi`), `storefront/views/shop.py`
  (cart, checkout, order detail), cart and order templates, forms.

## Open questions for planning

- One saved address per user, or an address book to choose from at checkout?
- Which fields: recipient name, phone, street lines, city, region, postcode, country? Is phone
  required?
- Is the address its own settings page, entered inline on the cart page, or both?
- Guests: the cart works logged out. Should checkout ask them to log in first (as now), then for an
  address?

## Answers (user, 2026-11-28)

- **Address book.** A user can save many delivery addresses. Each one has a label/category such as
  Home, Office or Other. One must be picked before an order can be placed.
- **Fields.** Address and phone are required. Adjust the shop-api database (models + migrations) for
  it.
- **Where.** Both: a dedicated delivery-address settings page, and inline on the cart page so a user
  at the cart never has to leave it to add or pick one.
- **Guests.** Log in first (as now), then add or pick an address before placing the order.
- Proposed items 3 (shop-api rejects an order without a delivery address) and 4 (each order stores a
  copy of its address; order detail shows it) are accepted.

## Delivered (closed 2026-12-01)

Merge gate: the first run (2026-11-29) failed on D-1. The fix landed in 43aa883. On fa6bc10, shop-api
has 330 tests passing and `makemigrations --check` clean, and shop-web has 232 tests passing. The
security-sensitive steps S1, S2, S3 and S10 were each security-reviewed and CLEARED WITH NOTES. There
was no code review of the branch.

Commits: d43f242, 6d9a61b, 2b80847, 7267a90, adce845, 47cf849 (merge-gate tests), 43aa883 (D-1).

### What changed

- **Address book (shop-api).** New `DeliveryAddress` model: label Home / Office / Other with a
  custom label for Other, recipient, phone (required), two street lines, city, region, postcode,
  country (django-countries, ISO 3166-1), and `is_default`. Each user can save up to 20. A user has
  at most one default, and saving a new default moves the flag. The rules live in
  `store/addresses.py` (create/update/delete/set-default). Every write locks the user's row and only
  sets fields on an allowlist. The REST endpoints are `/api/addresses/` and `/api/countries/`. They
  only ever return the requesting user's addresses, with no staff bypass. A foreign id gets the
  same 404 as a missing one. Writes are throttled at 30 a minute.
- **Orders need an address.** `POST /api/orders/` requires an `address_id` the user owns.
  `place_order` copies the address into 11 `shipping_*` columns on `Order`, and orders return it as
  `shipping_address`. Editing or deleting the saved address later leaves past orders unchanged.
  Orders placed before this change return `shipping_address: null`.
- **Storefront (shop-web).** An "Addresses" page (list, add, edit, set default, delete) is in the
  nav for logged-in users. The cart page lets the user pick an address or add one inline. It
  preselects this visit's pick, then the default, then the newest address. Place Order sends the
  chosen id, and anything that isn't a usable id gets "Choose a delivery address." and goes back to
  the cart. The order detail page shows the address the order shipped to. Guests log in first, as
  before.
- **Migrations.** `store` 0002 adds the address table and the `shipping_*` columns, which default to
  blank. 0003 adds a DB check on the label. Existing orders survive the migration.
- **Account.** `/api/auth/me/` now returns `full_name`, which pre-fills the recipient.

### Files

shop-api: `store/{models,addresses,serializers,services,views,urls,admin}.py`, migrations 0002 and
0003, `accounts/serializers.py`, `config/settings.py`, `requirements.txt`, README, and tests under
`store/tests/`.
shop-web: `storefront/{api,forms,countries,urls}.py`, `storefront/views/{shop,addresses}.py`, the
address templates and partials, `cart.html`, `order_detail.html`, `base.html`, `site.css`, README,
and tests under `storefront/tests/`.

### Decisions the diff doesn't explain

- **SQLite `transaction_mode = IMMEDIATE`** on `DATABASES["default"]` only. Two simultaneous saves
  could otherwise race past the 20-address cap or the one-default rule. `legacy_cms` is left alone
  because BEGIN IMMEDIATE fails on a read-only DB. The losing racer still gets "database is locked"
  (availability only).
- **Admin can't set `is_default`.** Only the service moves the default, so the one-default rule
  can't be broken from the admin. The order snapshot is read-only in admin.
- **Country is a strict choice field.** Non-string or very long input gets a 400 instead of saving
  blank or causing a 500.
- **The snapshot keeps personal data after the address is deleted.** This is by design, because an
  order has to show where it shipped.
- **Rolling back migration 0002 deletes every saved address.**

### Left open (not blocking)

- CMS Moderators are `is_staff`, so they can see customers' shipping names, phones and addresses on
  orders. This is a product decision.
- The address throttle is per process (no shared cache). It is documented in the README.
- Invalid-country 400s repeat the input back. A fixed `invalid_choice` message would stop that.
- An expired token on an inline POST sends the user to login with `next` set to a POST-only URL,
  which gives a 405. This is a pre-existing pattern in `middleware.py`.
- [PRE-EXISTING] `requirements.txt` uses version ranges with no hash-pinned lockfile. POST
  `/api/orders/` has no throttle. `DJANGO_DEBUG` is on unless set.
