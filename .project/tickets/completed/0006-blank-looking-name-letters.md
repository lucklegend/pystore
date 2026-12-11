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

## Delivered (2026-12-09)

**Behaviour.** A full name made only of characters that draw nothing is refused with "Enter your name." in the API
(register, me-update) and in the storefront forms (register, account). Such a character inside an otherwise visible
name is accepted and stored as typed. Both apps hold an identical `BLANK_CHARACTERS` set of 4,178 code points:
Unicode's Default_Ignorable_Code_Point property (4,174, copied as ranges from DerivedCoreProperties 15.0) plus
`BLANK_SYMBOLS`, which are U+2800 BRAILLE PATTERN BLANK, U+13441 and U+13442 (Egyptian hieroglyph full and half
blanks) and U+16FE4 KHITAN SMALL SCRIPT FILLER. No migration.

**Files.** `shop-api/accounts/names.py` (`is_visible`) and `shop-web/storefront/forms.py` (`is_visible`,
`validate_name_is_visible`). Tests in `shop-api/accounts/test_names.py` and `tests.py`, and
`shop-web/storefront/tests/test_forms.py`, `test_views_account.py` and `test_views_auth.py`.

**Decisions the diff doesn't explain.**
- The set is the whole default-ignorable property rather than the ticket's six characters, because no category test
  covers it and the property is Unicode's own list of characters a renderer draws as nothing. `unicodedata` doesn't
  expose it, so the ranges are copied.
- U+1D159 MUSICAL SYMBOL NULL NOTEHEAD was left out on the user's word: it has no Unicode property, its chart glyph is
  a dashed placeholder, and outside music fonts it shows as a box.
- U+13441, U+13442 and U+16FE4 were added after the step security review (N-1), on the user's word.
- The two copies can't share code (separate apps), so each test suite pins the same SHA-256 of the sorted set.
  Changing one copy means changing both, and both digests.
- Every non-ASCII character in source is written as an escape. The edit tools decode `\u` escapes into the literal
  invisible character, which is exactly what this ticket makes hard to see in review.

**Known, not fixed.** N-2 [PRE-EXISTING]: tag characters and variation selectors inside a visible name can carry
hidden text ("ASCII smuggling"). No code path sends names to a model, a search index or an identity comparison today.
N-3: a name with nothing visible plus a hidden character gets "Enter your name." rather than the hidden-character
message. Both reject; a test pins the order.

**Stages.** Implemented S1 (API) and S2 (storefront). Works-check WORKS. Step-scoped security review of S1: CLEARED
WITH NOTES, no findings. Merge gate PASS: shop-api 448, shop-web 305. Code review was not run.
