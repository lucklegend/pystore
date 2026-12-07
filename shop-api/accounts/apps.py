from django.apps import AppConfig
from django.conf import settings


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self) -> None:
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from django.contrib.auth.signals import user_logged_in, user_logged_out
        from django.db.models.signals import m2m_changed, post_save, pre_save

        from . import signals

        user_logged_in.connect(signals.record_login_session, dispatch_uid="accounts.record_login_session")
        user_logged_out.connect(signals.forget_login_session, dispatch_uid="accounts.forget_login_session")
        post_save.connect(
            signals.sync_moderators, sender=settings.AUTH_USER_MODEL, dispatch_uid="accounts.sync_moderators"
        )
        m2m_changed.connect(
            signals.drop_moderators_without_staff,
            sender=get_user_model().groups.through,
            dispatch_uid="accounts.drop_moderators_without_staff",
        )
        pre_save.connect(signals.keep_moderators_name, sender=Group, dispatch_uid="accounts.keep_moderators_name")
