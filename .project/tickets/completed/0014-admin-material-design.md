# 0014: Give the shop-api admin a Material Design look

Filed 2026-12-20.

## What the user asked for

About http://localhost:8001/admin: "can we do a revision on design using material ui theme? it seems to me that design
is too outdated."

## What exists

- `/admin/` is Django 5.2's stock admin, look included. There is no custom stylesheet and no `base_site.html` override.
- `shop-api/config/admin_site.py`: `ShopAdminSite` lists Store first and gives every list a per-page dropdown.
- Three templates are overridden, in `shop-api/templates/admin/`:
  - `pagination.html`: the per-page dropdown, with an inline style.
  - `store/payment/change_list.html`: the Payments totals table (0010), with its own `<style>` block.
  - `store/payment/mark_refunded_confirmation.html`: the refund confirmation.
- Django's admin has light, dark and auto modes, and takes its colours from CSS variables.
- The storefront (`shop-web/static/css/site.css`) has its own look: green accent `#2f5d50` (`#7fc1a9` in dark mode), 12px
  corners, system fonts.
- The CMS at `/cms/` is Wagtail's own admin, with a separate design.

## Ways to do it

Material UI (MUI) is a React component library, and the admin is server-rendered Django templates. Using MUI itself would
mean rebuilding the admin as a React app. The same look can be had in other ways. Versions checked on PyPI, 2026-12-20:

- **Our own Material stylesheet over Django's admin (suggested).** A `base_site.html` override and CSS that sets Django's
  variables and restyles the app bar, sidebar, cards, tables, fields and buttons. No new dependency, and the custom
  pages above keep working. The CSS needs re-checking when Django is upgraded.
- **django-material-admin 1.8.6.** Real Material Design, but last released in December 2021 and lists support only up to
  Django 3.2.
- **django-jazzmin 4.4.0.** Maintained and supports Django 5.2. Looks like AdminLTE and Bootstrap 5, not Material.
- **django-unfold 0.112.0.** Maintained and supports Django 5.2. Modern, but not Material, and needs Python 3.13 (the
  shop is developed on 3.12).

## Decided by the user (2026-12-20)

- Our own Material stylesheet over Django's admin. No theme package and no React.
- The storefront's green, not Material's blue or purple.
- Dark mode stays.
- `/cms/` is left alone.
- The admin is called "Offsure Shop admin" instead of "Django administration".
- The app bar is a plain surface, not filled green. Plan and design approved, with the mockup.

## Must keep working

- Payments totals, the refund confirmation, the per-page dropdown, and the order page's items and payments inlines.
- Phone widths, keyboard focus, readable contrast, and Django's light/dark switch if dark mode stays.
- Fonts and icons served by shop-api itself, so the admin doesn't depend on an outside CDN.

0010 changes the same Payments templates and is still open as PR #13. Start this from `main` once that is merged, on its
own branch.

## Delivered (2026-12-21)

The admin at `/admin/` has a Material Design look in the storefront's green, light, dark and auto, renamed "Offsure Shop
admin". No theme package, no React, nothing from an outside host. `/cms/` is unchanged.

- **Sheets:** `shop-api/static/shop_admin/css/`, 16 files linked from `templates/admin/base.html` in a fixed order
  (tokens and typography first; `pagination.css` after `change-list.css`, `selector-and-files.css` after `widgets.css`).
  Roboto and 40 Material Symbols are vendored in `static/shop_admin/fonts/` and `icons/` with their licences.
- **Settings:** `config/settings.py` serves `static/` and uses hashed (manifest) static storage. `collectstatic` must run
  on every release, or `/admin/` and `/cms/` answer 500 (README, "Deploying").
- **Tests:** `config/test_admin_theme.py`, `config/test_settings.py`, `config/test_admin_theme_pages.py`. Suite 842 passing.
- **Browser check (S12):** two rounds in Edge, light/dark/auto, 1440/1024/768/360, keyboard, forced colours, reduced
  motion, RTL. Round 1 found six defects; all fixed in round 2. Evidence in `.agent-work/0014-admin-material-design/`.

Decisions the diff doesn't explain:

- Edge doesn't scroll a partly visible control into view on focus. So list tables make the focused link, button or
  checkbox a scroll-snap point for 0.2s (`change-list.css`), and tabular inlines freeze the Delete column at the card's end
  and the "Add another" link at its start (`change-form.css`). User approved the phone look: "Unit price" sits under the
  frozen Delete column until scrolled.
- Known limit: scroll an inline table sideways by hand, then Tab in, and its first link is cut. Only freezing the first
  column as well would fix it.
- Date and clock popovers stay inside the window with anchor positioning and `position-try-fallbacks` (>=768px, behind
  `@supports`). In RTL they open at the link over their own field (user approved); the 180px/110px margins mirror
  Django's `DateTimeShortcuts.js` and need re-checking on a Django upgrade. In LTR at 768-920px with the drawer open they
  also cover their own link and field; user approved (2026-12-21).
- Not fixed: in RTL at <=1024px, Django's `responsive_rtl.css` padding on the inline "Add another" link beats ours.
- Only Edge was tested. Firefox, Safari, a real phone and a screen reader were not.
- Code review ran in three parts over three rounds and closed 2026-12-23 with no open findings (fixes in b75b541,
  e5b3151, a931f6a). Security review 2026-12-23: CLEARED WITH NOTES, no findings. Two pre-existing notes: the
  project sends no Content-Security-Policy (`pagination.html` keeps an inline `onchange` that a policy would block), and
  a file under `shop-api/static/admin/` would override Django's own admin assets. After deploy, check that `/static/`
  serves `.svg` and `.woff2` with the right content type and `nosniff`.
