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

## Delivered (2026-12-07)

Branch `feature-moderators-rename-guard`, commit `d8d69f8` plus the merge-gate tests. Stacked on PR #6's branch, so the
PR goes to `main` after #6 merges.

**Behaviour.** The group stored as `Moderators` can't be renamed. A `pre_save` receiver on `auth.Group`
(`keep_moderators_name`) refuses any save that would change that row's stored name, with
`ValidationError(code="moderators_rename")`. That covers ORM saves, `update_fields`, an explicit pk and `raw` fixture
loads. The Wagtail and `/admin/` group forms run the same rule (`refuse_moderators_rename`) in `clean_name`, so an
administrator sees "The Moderators group can't be renamed. Staff get their CMS access through this group by its name."
under Name, not a 500. Renaming other groups, editing Moderators' permissions and deleting Moderators work as before.
No migration.

**Files.** `accounts/signals.py` and `accounts/apps.py` hold the rule and the receiver. `accounts/cms_groups.py`,
`accounts/wagtail_users.py` and `config/settings.py` (`"wagtail.users"` → `"accounts.wagtail_users.ShopWagtailUsersConfig"`)
hold the Wagtail form. `accounts/admin.py` holds the `/admin/` form. The README has the deploy checks. Tests are in
`accounts/test_moderators_group.py`, `test_cms_groups.py` and `test_admin_groups.py`.

**Decisions the diff doesn't explain.**
- The guard is keyed on the *stored* name, not the instance, because `Group(pk=<moderators>, name="X").save()` looks
  like an add but updates Moderators.
- It enforces on `raw`, because a fixture rename is the same bypass.
- Refusing the rename outright also closes a worse variant the plan found: rename Moderators away, create an empty
  `Moderators`, and keep the restricted group out of the guard's sight.
- Deletes stay allowed. A delete drops the view-restriction links, so it takes access away and grants none.
- The Wagtail app config lives in its own module. A second `AppConfig` in `accounts/apps.py` would make Django fall
  back to a bare config for `accounts` and silently disconnect every accounts signal. `test_accounts_keeps_its_own_app_config` guards this.
- `/admin/` keeps Django's `GroupAdmin` and passes the form as a registration option.
- Finding the group by an immutable id was rejected. It needed a migration and still seeded by name.

**Accepted gaps.** `QuerySet.update`, `bulk_update` and raw SQL skip `pre_save`. None is reachable from either admin
or the API. The guard only protects a group still named `Moderators` at deploy: run the README's two deploy checks.

**Stages.** Implemented S1–S5. Works-check WORKS. Step-scoped security review of S1, S3 and S4: CLEARED WITH NOTES,
no findings. Merge gate PASS, 436 tests. Code review was not run.
