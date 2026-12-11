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

Not verified in a real browser (login needs shop-api running): open and close, the caret and the anchor
placement.

## Code review (2026-12-11)

Round 1 asked for changes in the CSS fallbacks, all fixed in `site.css`. Round 2 approved S1 with no open findings.

- CR-1: the floating-panel rules (fixed position, inset, margin, shadow) are gated in
  `@supports selector(:popover-open)`. Without the Popover API the menu sits inline in the header, rather than
  pinned over the page with no way to close it. The anchor block's condition is now popover and anchor support.
- CR-2: the menu items' hover and focus fall back to `var(--border)` and keep the browser's focus outline. The
  `color-mix()` fill, and `outline: none` with it, sit in a `color-mix()` `@supports` block, as the
  `.product-image` rule already does.
- CR-3: in the fixed fallback the panel lines up with the content column (`max(16px, (100% - 1120px) / 2)`), not
  the viewport edge.

Accepted limit: in a browser with the Popover API but no anchor positioning, on a narrow screen where the header
wraps taller than 64px, the fixed panel can cover the toggle. It still closes on Escape or a click outside.

## Security review (2026-12-11)

Cleared, with no findings. The username is still escaped automatically inside the button. Log out is still a POST
that needs the CSRF token. The X-Frame-Options default (DENY) keeps the page out of other sites' frames. The Wagtail
editor can't write the `id`, `popover` or `popovertarget` attributes, and a planted duplicate `account-menu` would
lose to the header's, which comes first. Visitors never get the menu.

Older residual risks, not from this ticket:
- The storefront renders CMS `intro` and `body` with `|safe`. HTML that reached those columns without passing
  through the editor (`home/legacy_import.py`, a direct database write) isn't limited by it.
- Embed HTML from oEmbed providers is rendered unchanged.
- The framing protection depends on no proxy in front stripping X-Frame-Options.
