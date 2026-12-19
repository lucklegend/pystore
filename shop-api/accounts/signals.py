"""Signal handlers, connected in AccountsConfig.ready()."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser, Group
from django.core.exceptions import ValidationError
from django.http import HttpRequest

from .models import LoginSession
from .services import SESSION_EPOCH_KEY, sign_out_epoch

# Wagtail's default group: CMS access plus add, change, publish and lock on pages.
MODERATORS_GROUP = "Moderators"

MODERATORS_RENAME_MESSAGE = (
    "The Moderators group can't be renamed. Staff get their CMS access through this group by its name."
)


def record_login_session(sender, request: HttpRequest, user: AbstractUser, **kwargs) -> None:
    """Remember the session a user signed in with, so sign_out_everywhere can end it."""
    request.session[SESSION_EPOCH_KEY] = sign_out_epoch(user)
    # Signing in over another user's session flushes it, which leaves the new one without a key until it is saved.
    if request.session.session_key is None:
        request.session.save()
    # Signing in again inside the same session keeps its key, so the row may already exist.
    LoginSession.objects.update_or_create(session_key=request.session.session_key, defaults={"user": user})


def forget_login_session(sender, request: HttpRequest, user: AbstractUser | None, **kwargs) -> None:
    LoginSession.objects.filter(session_key=request.session.session_key).delete()


def sync_moderators(sender, instance: AbstractUser, raw: bool, update_fields: frozenset[str] | None, **kwargs) -> None:
    """Staff who are not superusers moderate in the CMS; anyone who loses staff stops. Other groups are left alone."""
    if raw:  # loaddata: the user's groups arrive with the fixture
        return
    # A save that wrote neither flag (last_login, a password rehash, a name change) changed no privilege,
    # and the flags on the instance may be stale or unsaved, so they must not decide the groups.
    if update_fields is not None and not update_fields & {"is_staff", "is_superuser"}:
        return
    group = Group.objects.filter(name=MODERATORS_GROUP).first()
    if group is None:
        return
    if instance.is_staff and not instance.is_superuser:
        instance.groups.add(group)
    elif not instance.is_staff:
        instance.groups.remove(group)


def drop_moderators_without_staff(
    sender, instance: AbstractUser | Group, action: str, pk_set: set[int] | None, using: str, **kwargs
) -> None:
    """Take Moderators back from anyone a group write put there who is not staff, from either side of the relation.

    It only ever removes. Adding here would undo an administrator taking a staff user out of Moderators by hand.
    """
    if action != "post_add" or not pk_set:
        return
    group = Group.objects.using(using).filter(name=MODERATORS_GROUP).first()
    if group is None:
        return
    if isinstance(instance, Group):
        if instance.pk != group.pk:
            return
        candidates = pk_set
    else:
        if group.pk not in pk_set:
            return
        candidates = {instance.pk}
    # Read the flag from the database: an M2M write does not save it, so the instance's copy may be stale or unsaved.
    demoted = list(
        get_user_model().objects.using(using).filter(pk__in=candidates, is_staff=False).values_list("pk", flat=True)
    )
    if demoted:
        group.user_set.remove(*demoted)


def refuse_moderators_rename(pk: int | None, name: str, using: str) -> None:
    """Raise ValidationError if the group stored under `pk` is Moderators and `name` is anything else.

    The stored name decides, not the instance: Group(pk=<Moderators' pk>, name="X").save() is an add in memory
    but still an UPDATE of Moderators.
    """
    if pk is None:
        return
    stored = Group.objects.using(using).filter(pk=pk).values_list("name", flat=True).first()
    if stored == MODERATORS_GROUP and name != MODERATORS_GROUP:
        raise ValidationError(MODERATORS_RENAME_MESSAGE, code="moderators_rename")


def keep_moderators_name(
    sender, instance: Group, raw: bool, using: str, update_fields: frozenset[str] | None, **kwargs
) -> None:
    """Refuse renaming Moderators. sync_moderators and drop_moderators_without_staff find it by name (ticket 0005).

    A renamed group switches both off, so a customer ticked into it stays; renaming it and creating an empty
    Moderators would hide the restricted group for good. raw is not skipped: a fixture that renames it is the
    same bypass.
    """
    if update_fields is not None and "name" not in update_fields:
        return
    refuse_moderators_rename(instance.pk, instance.name, using)
