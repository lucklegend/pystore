# 0005 — Renaming the Moderators group gets past the staff-only check

Filed 2026-12-03. Split out of ticket 0004 (security review of S1 and S4, finding SEC-1, LOW,
pre-existing). The full write-up is in `.agent-work/0004-admin-demotion-keeps-moderators/security-review-S1-S4.md`
under "SEC-1". That directory isn't committed.

## What the user asked for

File this as its own ticket. Don't fix it inside 0004.

## The problem

Three places find the Moderators group by its name, `MODERATORS_GROUP`:
- `sync_moderators` (`shop-api/accounts/signals.py`)
- the receiver 0004 adds, `drop_moderators_without_staff` (same file)
- the cleanup migrations `0002_cms_moderators` and `0004_drop_non_staff_moderators`

When no group has that name, all of them do nothing. An administrator can rename the group in Wagtail.

This needs a staff CMS user who holds both `auth.change_user` and `auth.change_group`, plus a non-staff
account they control, such as a customer registered through the store API:

1. In Wagtail, go to Groups, open Moderators, rename it to `Moderators.` and save.
2. Go to Users, open the customer and tick `Moderators.`. The receiver finds no group called
   `Moderators` and returns, and so does the sync.
3. Rename the group back to `Moderators`. A rename sends no `m2m_changed`, so nothing looks at the
   membership again.

The customer stays in Moderators until the next full save of their user row. Customer-side saves
(`set_full_name`, `update_last_login`) use `update_fields`, which the sync skips.

## Impact

The customer passes Wagtail's group check for private pages restricted to Moderators
(`wagtail/models/view_restrictions.py`). This mostly matters as persistence: after the insider is
demoted, the account they planted can still read. It grants nothing in the CMS, `/admin/` or the store
API, because those re-check `is_staff`. Documents aren't affected today because
`WAGTAILDOCS_SERVE_METHOD = "direct"` already serves them publicly.

It's LOW because it needs a privileged insider, three deliberate steps, and two renames that Wagtail
logs (`wagtail.edit`).

## Fix options, from the review, to settle at planning

- A `pre_save` receiver on `auth.Group`, connected in `AccountsConfig.ready()` with an `accounts.<name>`
  `dispatch_uid`, that refuses to save the group currently named `MODERATORS_GROUP` under another name.
  This is the review's preference.
- Or the same check in a Wagtail `GroupForm.clean_name`, which only covers the UI.
- Or find Moderators by something an administrator can't edit, rather than by name. This touches the
  sync, the receiver and the migrations.
- Not recommended: a fail-closed receiver that treats any group holding Moderators' view restrictions as
  protected.

Whichever is chosen, add a regression test that tries the rename and asserts it's refused, or that the
membership is still dropped.

## Where it touches

- `shop-api/accounts/signals.py`, `shop-api/accounts/apps.py`.
- Possibly a Wagtail group form override (hooks or `WAGTAIL_USER_*` settings).
- Tests: `shop-api/accounts/test_services.py` (`ModeratorsSyncTests`) or a new test module.

## Depends on

0004 (`feature-admin-demotion-moderators`), which adds the receiver this has to protect as well.
