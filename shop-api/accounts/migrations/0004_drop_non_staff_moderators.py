"""Take Wagtail's Moderators group away from users who are not staff.

Demoting a user in /admin/ used to leave them in the group, where they could still read Moderators-only
private documents. The m2m_changed handler in accounts.signals stops new cases; this clears the old ones.
"""
from django.conf import settings
from django.db import migrations


def drop_non_staff_from_moderators(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    User = apps.get_model(settings.AUTH_USER_MODEL)
    group = Group.objects.filter(name="Moderators").first()
    if group is None:  # someone deleted or renamed Wagtail's default group
        return
    # Same rule as the post_save sync: not staff means not a moderator, superuser or not.
    group.user_set.remove(*User.objects.filter(is_staff=False, groups=group))


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_sign_out_epoch"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    # Reversing leaves memberships alone: the removed ones were invalid under 0001's access model.
    operations = [migrations.RunPython(drop_non_staff_from_moderators, migrations.RunPython.noop)]
