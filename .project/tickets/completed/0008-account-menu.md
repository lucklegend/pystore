# 0008: Account, Addresses and Log out move into a menu under "Hi, <username>"

Filed 2026-12-09.

## What the user asked for

"Account, Address and Logout should become a sub menu on the Hi, <username>. We should make it a menu when we show
down arrow in the name Hi, lucklegend."

So the greeting becomes a button with a down arrow, and opening it shows Account, Addresses and Log out.

## What exists today

`shop-web/templates/base.html`, for a logged-in shopper:

- The `nav-links` list shows Shop, the CMS pages, Orders, Addresses and Account, then Manage and CMS for staff.
- `nav-actions` shows Cart, a plain `<span class="muted">Hi, {{ shop_user.username }}</span>`, and a Log out
  `<form method="post">` with a CSRF token.

Styles are in `shop-web/static/css/site.css`. The storefront has no JavaScript bundle.

## Decided by the user (2026-12-09)

- Only Account, Addresses and Log out move into the menu. Orders, Manage and CMS stay in the top bar as now.

## Constraints, for planning

- Log out has to stay a POST form inside the menu.
- The menu must work by keyboard and screen reader, and on a narrow screen. A native `<details>` element or a
  small script are both possible.

## Where it touches

- `shop-web/templates/base.html`, `shop-web/static/css/site.css`
- Storefront view tests that assert the nav links, if any.

## Delivered (2026-12-11)

For a logged-in shopper or staff member, "Hi, <username>" in the header is now a button with a down arrow. It
opens a menu with Account, Addresses and Log out, in that order. Account and Addresses left the top bar; Orders,
and Manage and CMS for staff, stay there. Visitors see Log in and Sign up as before. Log out is still a POST form
with a CSRF token.

Files:
- `shop-web/templates/base.html`: the toggle button and the `#account-menu` popover replace the greeting span and
  the Log out form; two items removed from `nav-links`.
- `shop-web/static/css/site.css`: `.account-toggle`, `.caret`, `.account-menu` rules beside the header rules.
- `shop-web/storefront/tests/test_views_account.py`: the Addresses-before-Account order test now checks the order
  inside the menu.
- `shop-web/storefront/tests/test_account_menu.py` (new, 9 tests): the page parsed with `html.parser`, assertions
  scoped to `#account-menu`, `.nav-actions` and `.nav-links`.

Decisions the diff doesn't explain:
- The Popover API, not `<details>` or a script. It gives Escape, a click outside to close, focus return, the top
  layer and the expanded state to screen readers with no JavaScript. The storefront still ships no script.
- No `role="menu"`: that role promises arrow-key navigation a script would have to provide. It's a list of links
  in a disclosure, and Tab moves through it.
- Anchor positioning (menu under the button) is gated in `@supports (anchor-name: --a)`. Outside it, the menu sits
  at a fixed spot at the header's top right. A browser with no Popover API shows the three items inline.
- The caret is `aria-hidden`, so the button's accessible name stays "Hi, <username>".

Not verified in a real browser at the gate (login needs shop-api running): open and close, the caret and the
anchor placement. Unreviewed: no code review or security review ran.
