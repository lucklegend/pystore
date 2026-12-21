# Offsure

## Design system: Material 3

The shop-api admin (`/admin/`) follows **Material 3 Expressive, per https://m3.material.io/**. It is our own CSS laid
over Django's server-rendered admin, in `shop-api/static/shop_admin/`. "Material UI" in a request means this Material 3
look. The MUI React library would mean rebuilding the admin in React.

- Extend the existing sheets and the tokens in `tokens.css`. The tokens are named after Material 3's (`--md-sys-*`),
  with the shop's own surfaces as `--shop-*`.
- The accent colour is the storefront's green, with light, dark and auto themes. Fonts and icons are served by
  shop-api itself.
- m3.material.io loads its values with JavaScript, so a fetch of the page returns no values. Take them from Google's
  `material-components-android` docs and the `material-web` tokens instead.
- A ticket that changes the admin's look names Material 3 as its design system and points at
  `.project/tickets/completed/0014-admin-material-design.md`. That ticket records what was built and the decisions behind
  it.

The storefront (`shop-web`) moves to Material 3 next. Until that ticket lands it keeps its current look, and `/cms/`
(Wagtail) keeps its own.
