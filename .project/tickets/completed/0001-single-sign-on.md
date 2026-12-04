# 0001 — One database: move the CMS into shop-api, shop-web becomes a REST client

## Ask

The project should have one database. Today there are two:

- `shop-api/db.sqlite3` — shop users, auth tokens, categories, products, orders.
- `shop-web/db.sqlite3` — Wagtail CMS (pages incl. home page and its payment method section,
  images, documents, revisions), Django sessions, and an empty `auth_user` table that the CMS
  login (`/cms/login/`, `/django-admin/`) checks. shop-api accounts can't log into the CMS.

The user does not want two databases for one project, and wants every user credential to live
in shop-api only. Chosen direction (option B): move Wagtail and all of shop-web's data into
shop-api; shop-web keeps no database and reaches everything over REST.

## Requirements

1. **Wagtail lives in shop-api.** The CMS admin is served by shop-api and uses shop-api's own
   `auth_user` table directly — no shadow users, no syncing.
2. **Existing content survives.** Pages (home page, standard pages, payment method section),
   images, documents and their revisions currently in `shop-web/db.sqlite3` are carried over
   into shop-api's database, along with the media files they reference.
3. **shop-web has no database.** It renders CMS pages from shop-api over REST (e.g. Wagtail's
   API v2 or a purpose-built endpoint) alongside the shop data it already fetches. Sessions move
   off the database (e.g. signed cookies); assess what that exposes, since the session holds the
   API token.
4. **CMS access: staff and superusers only.** Normal (non-staff) users are rejected.
   - superuser → full Wagtail admin.
   - staff (not superuser) → CMS editor, not full admin.
   - Losing staff/superuser status in shop-api removes CMS access immediately, not at next login.
5. **One login covers both.** Logging in on the storefront also gets a staff/superuser into the
   CMS, and logging into the CMS also signs them into the storefront. Logging out from either
   clears both. The CMS and storefront now sit on different hosts (shop-api :8001, shop-web
   :8080) — the plan must solve this across hosts.
6. **Customers are unaffected.** Storefront login, registration, cart, checkout and orders behave
   as now.

## Pointers

- `shop-web/config/settings.py` — Wagtail apps, `DATABASES`, `SHOP_API_URL`.
- `shop-web/config/urls.py` — `/cms/`, `/django-admin/`, `/documents/`, Wagtail page routes.
- `shop-web/home/` — `HomePage`, `StandardPage` models and templates.
- `shop-web/storefront/` — API client (`api.py`), auth views, session helpers
  (`sign_in` / `current_user`), templates, tests.
- `shop-api/config/`, `shop-api/accounts/`, `shop-api/store/`.
- Follow the user's CLAUDE.md code rules.

## Decisions so far

- Option B chosen over keeping a read-only shadow user table in shop-web (option A): one source
  of truth, no syncing.
- Revocation is immediate.

## Delivered (closed 2026-12-01)

The code merged to main through PR #3 (87cf18f) on 2026-11-26. The PR went in before its checks had run, so
they were completed afterwards against main @ 5e30f33, which also holds ticket 0002, on branch
`ticket-0001-checks`:
- **Security re-review, round 2: CLEARED.** S5 SEC-1, SEC-5 and SEC-6 are resolved. The user's later commits
  9941d62, e99b7f2 and 0b5edbd were reviewed too, and none of them reopens a finding.
- **Works-check: WORKS.** Requirements 1–6 were exercised live on scratch copies of the databases.
- **Merge gate: PASS.** 52 new tests (fe41ab0). shop-api now runs 359 tests and shop-web 255, all OK, and
  `makemigrations --check` is clean.

Every security-sensitive step was security-reviewed and cleared, some with notes. There was no code review
of the branch.

Commits: baadb9f, fc9cb48, 9941d62, e99b7f2, 0b5edbd (merged as 87cf18f); fe41ab0 (merge-gate tests).

### What changed

- **One database.** Wagtail (pages, images, documents, revisions) runs in shop-api on shop-api's own
  `auth_user`. shop-web has `DATABASES = {}`. It renders CMS pages, the navigation and shop data from
  shop-api over REST, and uses signed-cookie sessions (HttpOnly, SameSite=Lax).
- **Legacy content import.** `manage.py import_legacy_cms` (in `shop-api/home/`) copies pages, images,
  documents and revisions from the old shop-web DB, which is attached read-only as `legacy_cms`. It matches
  users by username, refuses to run if the target already holds CMS content, and `--replace` refuses if
  media already exists.
- **CMS access.** A superuser gets the full Wagtail admin. A staff user who is not a superuser goes into
  **Moderators** and can publish. Anyone else is refused at `/cms/` and `/admin/`. `CmsStaffOnlyMiddleware`
  re-reads the user on every request, so losing staff or superuser status, or being deactivated, ends CMS
  access on the next request. `/django-admin/` is gone.
- **Cross-host sign-in.** The storefront (:8080) and the CMS (:8001) sign each other in with one-time
  handoff codes. A code is 256 bits, expires in 60 seconds, is bound to a state value of at most 128
  characters, and is spent even when the state is wrong. Redeeming needs shop-web's client secret, compared
  in constant time, and is throttled (scope `sso`). The first visit to `/cms/` signs a staff user in
  silently.
- **Logout everywhere.** Logging out on either side deletes the API token and bumps a per-user sign-out
  counter (`SignOutEpoch`, accounts migration 0003). Every `/cms/` and `/admin/` session older than the
  counter ends on its next request, including one whose session key has changed since login. Logging out on
  the storefront also empties the cart.
- **The API takes tokens only.** `SessionAuthentication` is removed, so a leftover session can't reach
  `/api/`.
- **Settings.**
  - `DJANGO_SECURE_COOKIES` turns on `__Host-` cookie names and `Secure`. Setting the old
    `SESSION_COOKIE_SECURE` or `CSRF_COOKIE_SECURE` variables now stops start-up with an error.
  - `DJANGO_NUM_PROXIES` sets how many proxies to trust in `X-Forwarded-For` for throttling.
  - DRF is pinned to `>=3.18.2,<3.19`.

### Decisions the diff doesn't explain

- Staff who aren't superusers go into Moderators, not Editors (gate, 2026-11-24).
- There is no CMS preview for now.
- Demoted staff lose the CMS only. Their storefront session stays, and the staff menu stays visible until
  their next login (documented in the README).
- `WAGTAILDOCS_SERVE_METHOD = direct`, so CMS documents are public even in private collections. Chosen by
  the user on 2026-11-25 and documented.
- The epoch check covers `/admin/` as well as `/cms/` (user, 2026-11-25).
- The API is token-only, with no session auth at all (user, 2026-11-25).
- In production the web server must serve `MEDIA_ROOT` at `/media/`. `media_patterns()` only works with
  DEBUG on.
- Runbook: never run `migrate --database legacy_cms`, and schedule `clearsessions`, because anonymous
  `/cms/login/` hits create session rows.

### Left open (not blocking)

- The shop-web session cookie is signed but not encrypted. Anyone holding it can read the API token,
  username, email, full name and staff flag.
- After a CMS-side logout, the storefront header keeps showing the user's name until its next call with
  the token. The token is already deleted.
- shop-web's SSO callback has no rate limit of its own. Guessing a code isn't feasible.
- Replaying an old storefront cookie brings back the cart and a token that no longer works. This follows
  from the signed-cookie design.
- The API throttle uses a per-process cache.
- Optional: a "Back to storefront" link on the Wagtail login page.
