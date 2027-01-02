# shop-api

Django + Django REST Framework backend for the shop, and the home of the Wagtail CMS. It owns customers, login tokens, categories, products, orders, CMS pages, images and documents. The storefront ([shop-web](../shop-web)) reads and writes everything through this API and has no database of its own.

## Run it

Requires Python 3.10+ (developed on 3.12). `py -3.12` picks the version even if an older Python is installed. Skip the `venv` line if `.venv` already exists.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python manage.py migrate
.\.venv\Scripts\python manage.py seed_store         # demo categories and products
.\.venv\Scripts\python manage.py bootstrap_site     # creates the Home and About pages (new installs only)
.\.venv\Scripts\python manage.py createsuperuser    # full admin and CMS access
.\.venv\Scripts\python manage.py runserver 127.0.0.1:8001
```

- Browsable API: http://127.0.0.1:8001/api/ (token only: the `/admin/` login cookie is not accepted, so it shows what an anonymous visitor sees)
- Django admin: http://127.0.0.1:8001/admin/ (you can also change order status here, and create staff)
- Wagtail CMS: http://127.0.0.1:8001/cms/

Upgrading an install that has CMS content in shop-web? Skip `bootstrap_site` and follow the migration runbook below.

## Endpoints

Authenticate with the header `Authorization: Token <key>`. The API takes no cookie sessions.

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/api/auth/register/` | anyone | `{username, email, password, full_name}` → `{token, user}`. `full_name` is required, up to 100 characters |
| POST | `/api/auth/login/` | anyone | `{username, password}` → `{token, user}` |
| POST | `/api/auth/logout/` | logged in | signs the user out everywhere: deletes the token and ends the user's CMS and `/admin/` sessions |
| GET | `/api/auth/me/` | logged in | current user |
| PATCH | `/api/auth/me/` | logged in | `{full_name}` → current user. `full_name` is required and can't be blank, so a name can't be cleared. Any other key is ignored. Throttled (`account`, 30/min, writes only) |
| POST | `/api/auth/handoff/` | logged in (token) | `{state}` → `201 {code, expires_in}`. Mints a one-time code for the CMS. 403 unless the user is CMS-eligible |
| POST | `/api/auth/handoff/redeem/` | the storefront | `{code, state}` plus header `X-SSO-Client-Secret` → login shape. Throttled. One generic 400 for every bad code |
| GET | `/api/cms/pages/resolve/` | anyone | a page or redirect payload for the storefront to render |
| GET | `/api/cms/navigation/` | anyone | menu items in tree order |
| GET | `/api/categories/` | anyone | not paginated |
| POST/PUT/PATCH/DELETE | `/api/categories/…` | staff | |
| GET | `/api/products/` | anyone | `?search=`, `?category=<id>`, `?ids=1,2`, `?ordering=price` (the PHP price), `?page=`, `?page_size=`. Each product carries `price` (PHP), `price_sgd` and `prices`: `{"PHP": "1250.00", "SGD": null}`, where `null` means it isn't sold in that currency |
| POST/PUT/PATCH/DELETE | `/api/products/…` | staff | `price_sgd` is optional, and `null` takes the product off sale in SGD. `prices` is read-only. Delete returns 409 if the product is in an order |
| GET | `/api/countries/` | anyone | `[{code, name, currency}]`, ISO 3166-1 alpha-2, sorted by name, not paginated. `currency` is `SGD` for Singapore and `PHP` for the rest. It applies while SGD is on: while it is off, every order is in PHP |
| GET/POST | `/api/addresses/` | logged in | your own delivery addresses, default first, not paginated. 400 `{detail}` past 20 addresses |
| GET/PUT/PATCH/DELETE | `/api/addresses/<id>/` | owner only, staff included | someone else's address is a 404 |
| GET | `/api/orders/` | logged in | your own orders; staff see all. Each carries `currency`, which its `unit_price`s and `total` are in, and `shipping_address`, or `null` on orders from before addresses. `payment` is `null` until payment is started, then carries `needs_refund` among its fields |
| POST | `/api/orders/` | logged in | `{items: [{product, quantity}], delivery_address: <id>}`; checks and reserves stock. A missing address or one that isn't yours is 400 `{delivery_address: ["Choose one of your delivery addresses."]}`. A Singapore address makes an SGD order while SGD is on; a product with no SGD price is then 400 under `items`. Optional `expected_currency` and `expected_total`, what the shopper was shown: if either no longer holds, nothing is ordered and the answer is 400 `{detail, code: "total_changed"}` |
| POST | `/api/orders/<id>/cancel/` | owner or staff | pending orders only; stock is returned. An order holding a paid payment that hasn't been refunded is refused with 400, and so is one while HitPay reports a payment in progress, or while an open HitPay request can't be closed because HitPay is off or didn't answer. Throttled (`cancel`, 10/min per user) |
| GET | `/api/payments/terms/` | anyone | `{enabled, currency, minimum_total, currencies}`. `currencies` maps `PHP` and `SGD` to their own `{enabled, currency, minimum_total}`, and the three top-level keys are PHP's. `minimum_total` is a string such as `"20.00"`, or `null` while that currency's payment is off |
| POST | `/api/payments/paymongo/webhook/` | PayMongo | authenticated by its signature only |
| POST | `/api/payments/hitpay/webhook/` | HitPay | authenticated by its signature only. See [Payments in SGD](#payments-in-sgd-hitpay) |

A name is stored as first and last name on `auth_user`, split at the first space (`"Mary Jane Smith"` is `Mary` and `Jane Smith`), so Wagtail and `/admin/` show it. A single-word name leaves the last name blank, and Wagtail's user forms require one when you edit that user in the CMS. Registration now requires `full_name`, so deploy shop-api and shop-web together: an older shop-web can't register anyone against this API.

Only staff can be in Wagtail's Moderators group. Migration `accounts.0004_drop_non_staff_moderators` removes the group from every user with `is_staff=False`, superusers included, and adding a non-staff user to the group (in `/admin/`, the CMS or code) is undone on save. Reversing the migration does not restore the removed memberships, and nothing records which ones it removed. Before you deploy, list who will lose the group with `Group.objects.get(name="Moderators").user_set.filter(is_staff=False)`.

The Moderators group can't be renamed, in Wagtail, in `/admin/` or in code, because staff are put in it by that name. The error reads "The Moderators group can't be renamed. Staff get their CMS access through this group by its name." Deleting the group is still allowed, and staff then lose their CMS rights until a group called Moderators exists again. Adding the guard needs no migration. Before you deploy, check that `Group.objects.filter(name="Moderators").exists()` is true: if the group was renamed earlier, the guard does nothing. Also check that `Group.objects.get(name="Moderators").user_set.filter(is_staff=False)` is empty, which shows no non-staff account was added before the guard. If it lists anyone, re-save that account in `/admin/` to remove it from the group.

Customers only see active products. Staff see inactive ones too.

**Delivery addresses.** Writable fields: `label` (`home`, `office` or `other`), `custom_label` (up to 50 characters, kept only with `other`), `is_default`, `recipient_name`, `phone`, `line1`, `line2`, `city`, `region`, `postcode`, `country` (alpha-2 code). Responses add `id`, `label_display`, `country_display`, `created_at` and `updated_at`.
- A user has at most one default. Your first address becomes the default whatever you send. Setting `is_default: true` on another moves the default there. Setting it false, or deleting the default, leaves you with none: nothing is promoted.
- Writes are throttled to 30 a minute per user.
- An order copies the address at checkout, so editing or deleting it later doesn't change past orders.

## The CMS

Wagtail's admin is mounted once, at `/cms/`. Pages are rendered by the storefront, not here: any other slash-terminated path (for example `/about/`) redirects to the storefront.

| Route | What |
|---|---|
| `/cms/` | Wagtail admin |
| `/cms/login/`, `/cms/logout/` | Wagtail's views wrapped with single sign-on (logout is POST only) |
| `/cms/sso/authorize/`, `/cms/sso/callback/` | the shop-api half of the SSO handshake |
| `/documents/…` | Wagtail document downloads |
| `/media/…` | uploaded images and documents, served by Django only while `DJANGO_DEBUG=1` |

**Who can use it.** A user needs to be active and either a superuser or staff. A staff user who is not a superuser is put in Wagtail's **Moderators** group automatically: they can add, edit and publish pages, and do not see Users or Settings. A superuser has the full admin. Customers are rejected. Create CMS staff in `/admin/` or with `createsuperuser`; users created in Wagtail's own user admin are not staff and cannot sign in. Removing someone's staff rights locks them out of the CMS at once, but the storefront keeps showing "CMS" and "Manage" until they log in again.

**Single sign-on across the two hosts.** One shop-api account covers the storefront (`:8080`) and the CMS (`:8001`).
- Opening `/cms/` while logged in as staff on the storefront signs you in silently, with no password. If that can't work (not logged in there, a customer, storefront unreachable, expired link), you get the normal Wagtail form, with one message where there is something to say. Only one silent attempt is made per session.
- Signing in with a password on the CMS form signs you in on the storefront too.
- Logging out on either side clears both. Wagtail's "Log out" signs the user out everywhere, bounces through the storefront and returns to the CMS login. A per-user sign-out counter ends every other CMS and `/admin/` session on its next request, even one whose session key has changed since login. The API takes tokens only, so deleting the token ends API access.
- A staff API token can be exchanged for a CMS session, by design. Treat staff tokens as CMS credentials.
- Sessions created by SSO last two weeks, whatever "Remember me" says.
- Run both servers. If the storefront is down, signing in to or out of the CMS ends on a browser error. Open `http://127.0.0.1:8001/cms/` again and you are in.

**Published changes appear on the storefront within a minute.** Wagtail redirects now apply only to slash-terminated paths such as `/old/`, not to every 404 as before. Page preview is turned off.

**Documents and images are public.** `WAGTAILDOCS_SERVE_METHOD` is `"direct"`, so anyone with the URL can fetch a file. Wagtail's private collections do **not** protect documents in this mode, and editors must not upload private files. Never add `html`, `htm`, `svg` or `xml` to `WAGTAILDOCS_EXTENSIONS` or to the image extensions: media shares an origin with the admin, so such an upload would be stored XSS against superusers.

## Migrating the CMS from shop-web

For an install whose pages live in `shop-web/db.sqlite3`. `import_legacy_cms` copies pages, revisions, images, documents, redirects, tags and the Site into shop-api and verifies them. Do it once.

1. Before the switch, save the HTML of `/` and `/about/` from the old shop-web.
2. Copy `shop-web/db.sqlite3` to `shop-api/legacy_cms.sqlite3` (or point `LEGACY_CMS_DATABASE` at it). It is only read.
3. `manage.py migrate`. **Never run `migrate --database legacy_cms`**: Wagtail's migrations cannot build a second database.
4. `manage.py import_legacy_cms --dry-run`. It runs every step and check, rolls back, and removes any files it copied.
5. `manage.py import_legacy_cms`.
6. Deploy the new shop-web and shop-api, then compare the main content of `/` and `/about/` with the saved HTML.
7. Once it is verified, delete `shop-web/db.sqlite3` and `shop-api/legacy_cms.sqlite3`.
8. Create CMS staff in `/admin/` or with `createsuperuser`.

Notes:
- The command fails and writes nothing on any mismatch. If shop-api already has CMS pages it exits 1; rerun with `--replace` to replace the pages `bootstrap_site` made. `--replace` still refuses while shop-api has images, documents, collections or tags, because deleting them would delete files the import is about to copy.
- Options: `--media-source` (shop-web's media folder, default `../shop-web/media`), `--site-url` (default `STOREFRONT_URL`) and `--database` (default `legacy_cms`).
- Users are matched by **username**: a source `admin` maps to whichever shop-api user is named `admin`. Unknown usernames are cleared and reported.
- Everyone is logged out once at the switch, because the storefront moves to signed-cookie sessions with new cookie names. Existing CMS sessions are also signed out once, because this deploy adds the sign-out counter (`migrate` creates it); silent SSO usually signs staff straight back in.

## Payments (PayMongo, test mode)

PHP orders are paid on a PayMongo checkout page. With no secret key, PHP payment is off: orders are placed and cancelled as before and the pay endpoints answer 503. SGD orders are paid through HitPay: see [Payments in SGD](#payments-in-sgd-hitpay). The expiry job, refunds and the Payments list below cover both.

**Keys.** Set `PAYMONGO_SECRET_KEY` and `PAYMONGO_WEBHOOK_SECRET` in the environment, or copy `.env.example` to `shop-api/.env` and fill them in. `.env` is git-ignored: never commit a key, and never put one in `settings.py` or shop-web.
- Use a **test-mode** secret key (`sk_test_…`) from the PayMongo dashboard while developing. Test mode takes no real money, and PayMongo's test card and wallet numbers work on its checkout page. The key's prefix picks which signature a webhook is checked against (test or live), so a live key switches the shop to live mode. Each payment records the mode it was made in, shown as **Mode** in the order's Payments in `/admin/`: a test-mode payment took no real money, so don't ship on it.
- With `DJANGO_DEBUG=0` the server refuses to start with a test key, since anyone could then pay with PayMongo's published test cards. To run a test-mode shop with debug off anyway (a staging copy, say), set `PAYMONGO_ALLOW_TEST_MODE=1`.
- `PAYMONGO_WEBHOOK_SECRET` is shown when you create the webhook in the dashboard. Without it every webhook is refused, and a payment is then confirmed only when the shopper returns to the order page.

**Webhooks locally.** PayMongo has to reach `POST /api/payments/paymongo/webhook/`, so run a tunnel to shop-api and register its public URL in the dashboard (Developers, Webhooks) for the event `checkout_session.payment.paid`:

```powershell
ngrok http 8001
# webhook URL: https://<your-tunnel>.ngrok-free.app/api/payments/paymongo/webhook/
```

The webhook only tells shop-api which session to look at. The order is marked paid only after shop-api asks PayMongo about that session, so a forged call can't pay an order. Any other tunnel works the same way.

**Unpaid orders expire.** A pending order holds its stock, so `expire_unpaid_orders` cancels each one older than `UNPAID_ORDER_HOURS` (default 24, at least 1) and gives the stock back. That is the same deadline past which Pay now is refused and that the order page shows as "Pay by", so set `UNPAID_ORDER_HOURS` in `shop-api/.env`, which the server and the job both read, rather than in one process's environment. A value in a process's environment overrides `.env` for that process only. For each order it first asks the order's provider (PayMongo for PHP, HitPay for SGD) about the order's unpaid sessions, including ones already recorded expired: an order found paid is marked paid (the webhook may never have arrived), and the rest have their sessions expired and are cancelled. With a provider off it can't ask it, so of that provider's orders it cancels only those with no open session and leaves the rest pending, then exits non-zero: their stock stays out of sale until the job has a key. It prints each order's outcome as it goes, and passes by an order that fails with an error, then exits non-zero so the scheduler shows the failure. An order that holds a paid payment that hasn't been refunded is reported as an error and left alone: check its status in `/admin/`. So is an order with a payment staff have to check (see **Refunds are manual**). An order with a HitPay payment, however old, is left until 15 minutes after its deadline, because a PayNow payment made just before it may still be on its way. That wait is no failure, with or without a HitPay key. After it, an order stays pending for as long as HitPay reports a payment on it in progress: each run says so. Until 24 hours past the deadline, that is no failure. From then on the run reports the order as an error and exits non-zero, because the payment was most likely abandoned while the order still holds its stock. The same goes for an order whose HitPay request can't be closed, or whose payment HitPay can't be asked about (a revoked key, for example). The job never cancels such an order: look the payment up in HitPay's dashboard, then set the order's status in `/admin/`. The deadline has no command-line option, because Pay now uses the same one. The job is not a check on read, because an order nobody opens would never be released.

```powershell
.\.venv\Scripts\python manage.py expire_unpaid_orders --dry-run   # list what it would cancel
.\.venv\Scripts\python manage.py expire_unpaid_orders             # cancel them
```

Run it every 15 minutes or so, as one scheduled job for each provider. The job spaces out its calls to HitPay, so a run with many SGD orders can take longer than 15 minutes, and on its own schedule it doesn't hold up the peso orders' stock. Schedule both, since each handles only its own provider's orders. Without `--provider`, a run handles them all. If you already have a single job scheduled, replace it with these two. Windows Task Scheduler (adjust the paths):

```powershell
schtasks /Create /SC MINUTE /MO 15 /TN "shop-api expire unpaid orders (PayMongo)" /TR "C:\path\to\shop-api\.venv\Scripts\python.exe C:\path\to\shop-api\manage.py expire_unpaid_orders --provider paymongo"
schtasks /Create /SC MINUTE /MO 15 /TN "shop-api expire unpaid orders (HitPay)" /TR "C:\path\to\shop-api\.venv\Scripts\python.exe C:\path\to\shop-api\manage.py expire_unpaid_orders --provider hitpay"
```

The job finds `shop-api/.env` from its own install folder, so it doesn't matter which folder the scheduler starts it in.

For cron, first make a folder for the lock files that only the job's user can open. Run this once as that user:

```bash
mkdir -m 700 "$HOME/.shop-api"
```

Then add both lines to that user's crontab:

```
*/15 * * * * cd /srv/shop-api && flock -n "$HOME/.shop-api/expire-paymongo.lock" .venv/bin/python manage.py expire_unpaid_orders --provider paymongo
*/15 * * * * cd /srv/shop-api && flock -n "$HOME/.shop-api/expire-hitpay.lock" .venv/bin/python manage.py expire_unpaid_orders --provider hitpay
```

Don't let two runs for HitPay overlap. Each paces only its own calls, so together they use up more of its limit. Task Scheduler skips a start while that task's last run is still going, by default, and `flock -n` does the same for cron. Neither stops a run you start by hand, so check that none is going first. Don't keep the lock files where another user on the server can read or write them, such as `/tmp`. Being able to read one is enough to hold its lock, and the job would then stop running without a message. If the folder is missing, `flock` fails with an error and the job doesn't run.

An order whose session can't be checked is left pending and tried again on the next run, and the command prints why. Either the provider didn't respond, the job found no key for it (its payment is off, or the key is set in the server's environment but not in `shop-api/.env`), or the shop is running in test mode and the order has an unpaid live-mode payment, which test mode can neither check nor close. In the last two cases, give the job the shop's key (the live one, in the last case) and let the next run handle it. Don't cancel the order by changing its status in `/admin/`: that returns the stock while a live payment can still land.

**Refunds are manual.** The shop has no refund feature: it sends no refund to PayMongo or HitPay. To refund, use the dashboard of the provider that took the payment (PayMongo for PHP, HitPay for SGD), then record the refund in `/admin/`. What this section says of the PayMongo dashboard holds for HitPay's too. Money can land on an order that is already cancelled, for example when the shopper paid just as the order was cancelled, or on a session the shop had already recorded expired. Such a payment is recorded as paid with `needs_refund` set. A payment that lands on a pending order which already holds an unrefunded paid payment is recorded the same way, flagged `needs_refund`. That order stays pending for staff, who refund the flagged payment in the dashboard, record the refund, and then set the status by hand. Pay is refused for such an order, with "This order has already been paid." Staff who cancel a paid order in `/admin/` refund it in the dashboard too: setting an order to Cancelled there marks its unrefunded paid payments as needing a refund, so the order shows under the **needs refund** filter on Orders, and a message says so.

Cancelling an order in `/admin/` doesn't close its HitPay payment request, and the shopper may still be able to pay an open one. A warning says so when the order has one: find the request in HitPay's dashboard by its session id, and close it there if you can. If it is paid anyway and HitPay is on, the webhook records the payment and marks it as needing a refund, or as one staff have to check.

To record a refund, open **Store → Payments** and find the payment: the **refund** filter's **Awaiting refund** choice lists every flagged payment, and an order's Payments section on its page shows the same payment's provider and reference (PayMongo's starts with `pay_`). Tick it, choose **Mark selected payments as refunded**, and confirm on the next page, which lists each payment and its order's status. That clears **Needs refund** on the payment and records the date it was marked, shown as **Refunded**. It can't be undone in `/admin/`, and each payment marked gets an entry in the payment's history. Only payments that aren't already refunded, and are either paid or flagged **Needs refund**, can be marked; others are skipped, and the page says so. When the provider reported more than one payment on a request, the page names each, and all of them must have been refunded. If it reports another while the page is open, that payment is skipped with a warning. A refunded payment stays paid, so the order's status doesn't change: an order that is still Paid or Shipped gets a warning, and staff cancel it if it shouldn't ship.

**Payments staff have to check.** **Needs refund** on a payment that is still Open or Expired means money may have arrived on it, but the provider couldn't confirm it. This happens mainly with HitPay, for instance when a PayNow code is paid after its request was deleted. An open payment that its provider says it doesn't have is flagged too, by the expiry job or when the shopper comes back from the payment page. That is what a changed account looks like, so look it up in the account it was made on. Until staff clear the flag, the shopper can't pay or cancel the order, the storefront says the payment is being checked, and the expiry job leaves the order, with an error. Look the payment up in the provider's dashboard, then do one of these:

- **Money arrived, and you refund it.** Refund it there and mark the payment refunded, which also records it as paid, with no paid time.
- **Money arrived, and you accept it.** On the order page, set the status to Paid and untick **Needs refund**. If you cancel that order later, the payment is flagged again, because the shop has no other record of the money. Other payments on the same order don't change that.
- **No money arrived.** Untick **Needs refund** on the order page. The shopper can then pay or cancel, and the expiry job can cancel the order. If the order is later paid another way and you cancel it, this payment is flagged once more, because the shop can't tell this case from the one above.

**A second payment on the same request.** If HitPay reports another payment on a request already recorded as paid or refunded, the payment is marked **Needs refund** again and the Payments list names the second one: "Awaiting refund (second payment: …)". Refund only that payment in HitPay's dashboard, then untick **Needs refund** on the order page. Don't use **Mark selected payments as refunded** for it, which records the order's own payment as refunded. If the order is cancelled as well, or its own payment was already due back, the list says "Awaiting refund (this payment; check second payment too: …)": refund both, then mark the payment refunded. The shop doesn't record that you refunded a second payment, so look it up in the dashboard first in case that is done.

Unticking lasts. The same event sent again, or another run of the job, doesn't bring the flag back, and the order's history says who unticked it and when. The flag does come back for something new: a payment it wasn't raised for, even on an order you have since marked Paid, or HitPay confirming money that the order can't take. If you accepted money that HitPay had given no payment id for, and HitPay confirms it later, the flag comes back once more, because the shop can't tell that it is the same money. If something new arrives while you have the order page open, or HitPay confirms the payment, saving leaves the box ticked.

A refunded payment no longer blocks Pay, cancelling the order, or setting a paid order back to Pending, and `expire_unpaid_orders` can cancel a pending order whose only paid payment was refunded. If a shopper pays such an order again, it is marked paid. A payment refunded before this feature existed can't be told apart from one that never needed a refund, so mark those once: filter or search Payments for the `pay_` reference shown in the PayMongo dashboard, and mark them.

On the order page, **Needs refund** is the only thing on a payment staff can change, and it can only be cleared, not set: unticking it means no refund is due, and saving clears it without recording a refund. A status that staff didn't change is never saved, so an order paid while its page was open stays paid. A status that staff did change isn't saved either if the order was paid or cancelled after its page was opened: an error says so, and staff reload the page and try again. Moving an order out of Cancelled while one of its payments is still marked as needing a refund shows a warning and leaves the box ticked, so untick it if no refund is due. An order with a paid payment that hasn't been refunded can't be set back to Pending. Neither can a shipped or cancelled order, refunded or not: the shopper places a new order instead.

**Stock follows the order's status.** Placing an order takes its stock. Cancelling returns it, once, whether the shopper, the expiry job or staff in `/admin/` cancel, so don't add it back by hand. Once an order has been set to Shipped its stock never comes back by itself, even if staff set it to Paid again: cancelling it shows a warning, and staff add the goods back in Products if they have them. Setting a cancelled order to Paid or Shipped takes its stock again, and is refused if there isn't enough left. Orders from before this was tracked (migration `0006_order_stock_state`) are recorded from their status. Until then a cancel in `/admin/` didn't return stock, and the migration doesn't correct that.

**The Payments list.** **Store → Payments** in `/admin/` lists every PayMongo checkout session and HitPay payment request the shop has started, newest first, whatever its status. Each row shows its order, the shopper, the amount, mode, method, status, paid time, provider reference and refund. Filter by provider, status, method, mode, paid date, refund (**Awaiting refund** or **Refunded**), and **By order: Pending, already paid**, which finds a pending order that holds an unrefunded paid payment. The date drill-down above the list narrows by the paid year, month and day. Search takes an order number (`12` or `#12`, which finds only that order's payments), a provider reference (PayMongo's start with `pay_`) or a session id (PayMongo's start with `cs_`; HitPay's is its payment request id). Above the list, totals cover every payment the filters, search and drill-down match, across all pages. They count paid payments only, since open and expired sessions took no money, and by the money received, not the amount asked for. A HitPay payment whose received amount isn't known is left out, and a line under the totals says how many were. They show one row per mode and currency: received, refunded, awaiting refund, and net (received minus refunded). Nothing is converted between currencies. Test and live money are never added together, and test rows are marked "No real money". Every active staff user and superuser sees the list and can mark payments refunded: no permission has to be granted. Payments can't be added, edited or deleted there, and the payment page is read-only. `/admin/` times, the report's days included, are Manila time (`TIME_ZONE`); the database still stores UTC.

## Payments in SGD (HitPay)

SGD is on only when both `HITPAY_API_KEY` and `HITPAY_SALT` are set. Until then the storefront shows no "Shipping to" picker, and a Singapore address orders and pays in PHP. Set the key without the salt and the server refuses to start. An order already placed in SGD stays SGD, so it can't be paid while HitPay is off.

With SGD on, an order shipping to Singapore is in SGD and paid through HitPay. Any other is in PHP and paid through PayMongo. SGD prices are never converted from PHP: set **Price (SGD)** on each product, in `/admin/` or the storefront's product forms. A product without one isn't sold in Singapore, and the **No SGD price** filter on Products lists them. The smallest SGD order payable is S$0.50.

**Settings.** Set these in the environment or in `shop-api/.env`, except `HITPAY_ALLOW_TEST_MODE`.

- `HITPAY_API_KEY`: the business API key.
- `HITPAY_SALT`: the salt of the webhook endpoint you register (below), **not** the salt shown beside the API key. With the wrong one every webhook is refused.
- `HITPAY_API_URL`: `https://api.hit-pay.com` (live, the default) or `https://api.sandbox.hit-pay.com` (test). No `/v1` or any other path. Nothing else is accepted: the server refuses to start. The address alone decides whether the shop treats payments as live or test, so a sandbox key needs the sandbox address. The sandbox is a separate account, with its own keys, webhook and salt.
- `HITPAY_ALLOW_TEST_MODE`: with `DJANGO_DEBUG=0` the server refuses to start with a key and the sandbox address unless this is `1`. It is read from the environment only, not from `.env`.

**Webhook.** In HitPay's dashboard, register `https://<shop-api>/api/payments/hitpay/webhook/` for the event `payment_request.completed`, and copy that endpoint's salt into `HITPAY_SALT`. Locally, use a tunnel as for PayMongo. As there, a webhook only tells shop-api what to ask about: the order is marked paid only after HitPay confirms the request, with the amount, currency and order it was made for.

**HitPay account settings.**

- Turn off adaptive pricing and fees paid by the customer. Either can make the amount paid differ from the order's total, and the order is then not marked paid: the payment is flagged for staff. Payments, the order page and the refund confirmation then show the amount and currency received beside those asked for.
- Turn off any payment method HitPay can't refund. The checkout page offers every method the account has on for SGD, and a refund in the dashboard is the only way to return money.

**Switching HitPay off.** An SGD order with an open payment request can't be cancelled by its shopper, by staff through the API or by the expiry job until HitPay is back on and answers, because the request could still be paid. The shopper is asked to try again in a few minutes. If HitPay will stay off, close the request in HitPay's dashboard and then cancel the order in `/admin/`, which still allows it, with a warning.

**Changing the HitPay account.** Settle every open SGD order first: paid, cancelled or expired. Another account's key can't see the old account's requests, so an order with an open one can't be checked, and the shop flags it for staff.

**Not yet verified with HitPay.** The integration was written from [HitPay's docs](https://docs.hitpayapp.com) and hasn't been run against its sandbox or live API. Check these there before using live keys:

- Whether a Philippine-registered account can create payment requests in SGD. HitPay's docs give such an account PayNow in SGD as a cross-border method and card payments in PHP only, and also say to create payment requests in your home currency. If SGD requests are refused, leave HitPay off.
- What happens to a PayNow code that is paid after its request was deleted, which the shop does when an order is cancelled. The shop counts on a webhook, and flags the payment for staff.
- Whether, and for how long, HitPay retries a webhook that was answered 503.

HitPay's docs also give PayNow a maximum of S$5,000 per online payment. The shop doesn't check it.

## Admin look

`/admin/` has a Material Design look in the shop's green, in light and dark. The sheets, the Roboto font and the icons are in `static/shop_admin/`, and nothing loads from another site. `runserver` serves them as they are, so a hard reload shows an edit and nothing needs collecting. Each of `fonts/` and `icons/` has its own `LICENSE` and a `README.txt` that names the package and version. Never add files under `static/admin/`: they would silently replace Django's own.

`templates/admin/base.html` links the sheets, after Django's `responsive.css`. After a Django upgrade, check it against Django's `admin/base.html` (the `responsive` block), check `templates/admin/pagination.html` the same way, and look over each admin page for a stock colour or a broken layout.

## Configuration

| Variable | Default |
|---|---|
| `DJANGO_SECRET_KEY` | dev-only key. **Required** (non-default) when `DJANGO_DEBUG=0` |
| `DJANGO_DEBUG` | `1` |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` |
| `DJANGO_SECURE_COOKIES` | `0`. Set `1` over HTTPS: cookies get the `__Host-` prefix and `Secure`. Pair it with HSTS in the web server |
| `DJANGO_NUM_PROXIES` | `0`. Reverse proxies in front of shop-api, used for the throttle's client address. A wrong value lets clients dodge the throttle with a forged `X-Forwarded-For` |
| `STOREFRONT_URL` | `http://127.0.0.1:8080` |
| `SHOP_API_PUBLIC_URL` | `http://127.0.0.1:8001` (also the base of `MEDIA_URL`) |
| `SSO_CLIENT_SECRET` | dev-only value. Must equal shop-web's. **Required** (non-default) when `DJANGO_DEBUG=0`; use `secrets.token_urlsafe(32)` or stronger |
| `SSO_CODE_TTL_SECONDS` | `60` |
| `PAYMONGO_SECRET_KEY` | empty, so payment is off. Also read from `shop-api/.env` |
| `PAYMONGO_WEBHOOK_SECRET` | empty, so every webhook is refused. Also read from `shop-api/.env` |
| `PAYMONGO_API_URL` | `https://api.paymongo.com/v1`. Must start with `https://`, or the server refuses to start |
| `PAYMONGO_ALLOW_TEST_MODE` | `0`. Set `1` to allow a test key (`sk_test_…`) when `DJANGO_DEBUG=0`; without it the server refuses to start with one |
| `HITPAY_API_KEY` | empty, so SGD is off. Also read from `shop-api/.env` |
| `HITPAY_SALT` | empty. **Required** when `HITPAY_API_KEY` is set. Also read from `shop-api/.env` |
| `HITPAY_API_URL` | `https://api.hit-pay.com` (live). The only other value accepted is `https://api.sandbox.hit-pay.com`. Also read from `shop-api/.env` |
| `HITPAY_ALLOW_TEST_MODE` | `0`. Set `1` to allow the sandbox when `DJANGO_DEBUG=0` |
| `UNPAID_ORDER_HOURS` | `24`, at least 1. How long a pending order may stay unpaid, for both Pay now and `expire_unpaid_orders`. Also read from `shop-api/.env`, the place to set it |
| `LEGACY_CMS_DATABASE` | `legacy_cms.sqlite3` next to `manage.py` (import input only) |

`requirements.txt` pins `djangorestframework>=3.18.2,<3.19`.

## Deploying

- **Secrets.** With `DJANGO_DEBUG=0` the server refuses to start without non-default `DJANGO_SECRET_KEY` and `SSO_CLIENT_SECRET`, or with a test-mode `PAYMONGO_SECRET_KEY` unless `PAYMONGO_ALLOW_TEST_MODE=1`, or with a `HITPAY_API_KEY` for the sandbox unless `HITPAY_ALLOW_TEST_MODE=1`.
- **Going live.** Switch to a live PayMongo key (and, for SGD, a live HitPay key, salt and address) on a clean database. On a database that took test payments, first filter Orders in `/admin/` by **payment mode** Test: a paid order there took no real money, so don't ship it.
- **Turning on SGD.** Run `manage.py migrate` (existing orders become PHP), deploy shop-api and shop-web, and only then set the HitPay keys. An older shop-web would show an order in pesos that shop-api places in SGD.
- **HTTPS.** Set `DJANGO_SECURE_COOKIES=1`. Behind a TLS-terminating proxy, the proxy must pass the original scheme and `SECURE_PROXY_SSL_HEADER` must be set to match. The settings do not set it, and without it an `http://` `next` to an allowed host passes the redirect check. The shop-web to shop-api link (`SHOP_API_URL`) carries the client secret and tokens, so it must be HTTPS or a private network.
- **Static files.** Run `manage.py collectstatic --noinput` on every release, before the server starts. With `DJANGO_DEBUG=0` file names carry a content hash, and the list of them is written by `collectstatic`: without it every page that links a static file answers 500: `/admin/`, `/cms/` and the browsable `/api/` pages (JSON clients are unaffected). Serve `staticfiles/` (`STATIC_ROOT`) at `/static/` from the web server. A hashed name never changes, so it may be cached for a year (`Cache-Control: public, max-age=31536000, immutable`).
- **Media.** Django serves `/media/` only with `DJANGO_DEBUG=1`. In production the web server must serve `MEDIA_ROOT` at `/media/`, with `X-Content-Type-Options: nosniff`.
- **HitPay's request limit** covers the whole shop, so a shopper's calls are bounded: Pay now and Cancel take 10 a minute per user each, PHP orders included, and the payment check 30. For an SGD order, a check asks about at most two payment requests, open ones first. `expire_unpaid_orders` asks about them all, at most 30 calls a minute, which is about ten orders a minute at three calls each. Schedule it once for each provider (see **Unpaid orders expire**), so PHP orders don't wait for that. As it asks about every request, once an SGD order has had 10 requests in the key's mode, whatever their status, Pay now makes no more: it still hands back an open one, and otherwise tells the shopper to cancel the order and order the items again. Presses sent together can pass 10 by one batch. PayMongo has no such limit.
- **Throttle.** The redeem, address-write, Pay now, Cancel and payment check throttles use a per-process cache, so with several workers the limit applies per worker.
- **Sessions.** Schedule `manage.py clearsessions` (daily is fine). Anonymous visits to `/cms/login/` create session rows that nothing else removes.
- **Login attempts.** There is no rate limit on password attempts at `/cms/login/`. Add one in the web server.
