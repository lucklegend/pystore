"""Signal handlers, connected in AccountsConfig.ready()."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser, Group
from django.http import HttpRequest

from .models import LoginSession
from .services import SESSION_EPOCH_KEY, sign_out_epoch

# Wagtail's default group: CMS access plus add, change, publish and lock on pages.
MODERATORS_GROUP = "Moderators"


def record_login_session(sender, request: HttpRequest, user: AbstractUser, **kwargs) -> None:
    """Remember the session a user signed in with, so sign_out_everywhere can end it."""
    request.session[SESSION_EPOCH_KEY] = sign_out_epoch(user)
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
