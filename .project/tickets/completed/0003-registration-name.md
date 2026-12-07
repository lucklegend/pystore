# 0003 — Ask for a name at registration

Filed 2026-11-28. Split out of ticket 0002 (delivery address book).

## What the user asked for

Registration asks the customer for their name, so it is stored on the account. Ticket 0002
pre-fills a new delivery address's recipient name from the account's `full_name`; today accounts
hold no name, so that pre-fill is usually empty.

## Where it touches

- shop-api `accounts/`: user model or profile, registration serializer, `/api/auth/me/` (0002 adds
  `full_name` to it).
- shop-web: registration form and template, account details page if one exists.

## Open questions for planning

- One full-name field, or first and last name?
- Required at registration, or optional with a prompt later?
- Can existing users add or edit their name from an account page?

## Decisions (2026-12-02, before planning)

- One full-name field, not first and last name.
- Required at registration.
- Existing users can add or edit their name on an account page.

## Delivered (2026-12-06, PR #6, merge gate passed)

- **Behaviour.** Registration requires one full name of up to 100 characters. A logged-in shopper can add
  or change it at `/account/` in shop-web, and through `PATCH /api/auth/me/` in shop-api (throttled as
  `account`, writes only). The name is stored as first and last name on `auth_user`, split at the first
  space, so Wagtail and `/admin/` show it. It pre-fills the recipient on the first delivery address.
- **Validation.** A name needs at least one visible character. Whitespace and categories Cc, Cf and Cs don't
  count (CR-1). Bidi overrides and isolates are rejected as hidden characters, and bidi marks are allowed.
  shop-web mirrors the API's rules, and the API's 400 is the backstop.
- **Where.** shop-api: `accounts/names.py`, `serializers.py`, `views.py`, `signals.py`. shop-web:
  `storefront/forms.py`, `views/account.py`, `session.py`, `api.py`, the `account.html` template, the nav.
- **Decisions the diff doesn't explain.**
  - The SEC-1 fix in `signals.py` means a login no longer re-adds Moderators to staff an administrator
    removed from that group by hand.
  - `/account/` re-reads the user on every view, so a name changed in the CMS shows up. It writes the
    session only when the record changed (CR-2).
  - Deploy shop-api and shop-web together: an older shop-web can't register anyone against this API.
- **Split out.** SEC-2 became ticket 0004. CR-4, names made only of blank-looking letters such as U+3164,
  became ticket 0006.
