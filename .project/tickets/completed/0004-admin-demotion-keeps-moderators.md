# 0004 — Demoting a user in /admin/ leaves them in Moderators

Filed 2026-12-02. Split out of ticket 0003 (security review of S2, finding SEC-2, LOW,
pre-existing). The full write-up is in `.agent-work/0003-registration-name/security-review-S2.md`
under "SEC-2". That directory isn't committed.

## What the user asked for

Fix this as a follow-up to 0003. Don't fix it inside 0003.

## The problem

Suppose an administrator demotes a staff user in Django's `/admin/`: they untick "Staff status" and
save, leaving the Moderators box ticked as it is shown. The user then ends up with `is_staff=False`
but is still in the Moderators group.

1. `ModelAdmin.save_model` does a full save. `sync_moderators`
   (`shop-api/accounts/signals.py`) runs and removes Moderators.
2. Then `ModelAdmin.save_related` → `form.save_m2m()` sets `groups` from the submitted form. That
   puts Moderators back.

The opposite direction fails safe. Ticking Staff without ticking Moderators ends with no Moderators.

This was reproduced on the test database. `main` behaves the same way. The SEC-1 fix from ticket
0003 neither causes nor fixes it, because this save is a full save.

## Impact

The CMS, `/admin/` and the store API all re-check `is_staff` from the database, so those stay
closed to the demoted user. But a private Wagtail document collection restricted to the Moderators
group is served outside the `/cms/` gate, so it stays readable. Any future group-based permission
check would also inherit the stale membership. This is LOW because it needs an administrator to do
the demotion through `/admin/` without unticking the group.

## Fix options, from the review, to settle at planning

- An `m2m_changed` receiver on `User.groups.through` (`post_add`, `post_remove`, `post_clear`) that
  checks Moderators membership against the saved `is_staff`/`is_superuser`.
- Or a `UserAdmin.save_related` override that reconciles after `super()`, using the instance
  refreshed from the database.
- Or remove `groups` from the admin form for staff users, so demotion has to untick it.

Whichever is chosen, add a regression test that demotes through the `/admin/` change view and
asserts the user's groups afterwards.

## Where it touches

- `shop-api/accounts/signals.py`, or a custom `UserAdmin` in `shop-api/accounts/admin.py`.
- `shop-api/accounts/test_services.py` (`ModeratorsSyncTests`) or the CMS access tests.

## Delivered (2026-12-06, PR #6, merge gate passed)

- **Behaviour.** Only staff can be in Moderators. An `m2m_changed` receiver on `User.groups.through`
  (`post_add` only) re-reads `is_staff` from the database and silently removes Moderators from anyone who
  isn't staff, superusers included. It never adds the group. Demoting someone in `/admin/` now drops them
  from the group even when the box stays ticked.
- **Data.** Migration `accounts.0004_drop_non_staff_moderators` removes existing non-staff members. Its
  reverse is a no-op, and the shop-api README says so (CR-3). The dev DB had no such members.
- **Where.** `shop-api/accounts/signals.py`, `apps.py`, `migrations/0004_drop_non_staff_moderators.py`,
  `README.md`. Tests are in `test_services.py`, `test_admin_users.py` and `test_moderators_cleanup.py`.
- **Decisions.**
  - The group is dropped silently, with no form error.
  - The cleanup migration ships.
  - A signal receiver rather than a `UserAdmin` override, so the CMS, the shell and `/admin/` are all
    covered.
- **Known limits.** These are from the security review notes. A race exists on PostgreSQL only
  (`select_for_update` would fix it). An operator `loaddata` that demotes a member keeps the membership.
  The group is found by its name, which is ticket 0005.
