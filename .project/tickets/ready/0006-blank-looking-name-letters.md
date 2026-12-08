# 0006: Names made only of blank-looking letters pass as visible

Filed 2026-12-06. Split out of ticket 0004's code review, correction round 1: finding CR-4, LOW.
The finding is against 0003/S1. The write-up is in `.agent-work/0004-admin-demotion-keeps-moderators/review.md`
under "Correction round 1", which isn't committed.

## What the user asked for

Fix this in its own PR, separate from PR #6 (tickets 0003 and 0004).

## The problem

A full name has to contain at least one visible character. The API checks this in `is_visible` in
`shop-api/accounts/names.py`, and the storefront checks it in `validate_name_is_visible` in
`shop-web/storefront/forms.py`. Both treat whitespace and categories Cc, Cf and Cs as not visible. These
characters draw nothing, yet still count as visible:

- U+3164 HANGUL FILLER, U+115F and U+1160 (choseong and jungseong fillers), U+FFA0 (halfwidth filler):
  category Lo
- U+2800 BRAILLE PATTERN BLANK: So
- U+034F COMBINING GRAPHEME JOINER: Mn. The branch-wide security review flagged it as N-1.

A name made only of these characters is saved and shows as blank in Wagtail, in `/admin/`, and as the
pre-filled recipient on an address. The harm is the same as CR-1's, which was zero-width characters.

## Fix direction, from the review

No Unicode category covers these characters. Add an explicit set of blank-rendering code points to the
visible check in both apps, and keep the two apps in step, as the existing mirror does. Add tests for each
code point alone and inside an otherwise visible name, which should be accepted.

## Where it touches

- `shop-api/accounts/names.py`, `shop-api/accounts/test_names.py`
- `shop-web/storefront/forms.py`, `shop-web/storefront/tests/test_forms.py`

## Branching

`names.py` only exists on `feature-admin-demotion-moderators` (PR #6). Branch from `main` once PR #6 has
merged, or from that branch if this has to start sooner.
