from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.accounts'

    def ready(self):
        from . import checks  # noqa: F401  (registers system checks)
        from . import jobs  # noqa: F401  (registers the phone-challenge cleanup job and schedule)
        from django.db.models.signals import post_migrate

        from .emails import register_kinds
        from .roles import sync_role_groups

        register_kinds()
        from django.contrib.auth.signals import user_logged_in, user_logged_out
        from .session_security import login_succeeded, logged_out
        user_logged_in.connect(login_succeeded, dispatch_uid="security.login", weak=False)
        user_logged_out.connect(logged_out, dispatch_uid="security.logout", weak=False)
        post_migrate.connect(sync_role_groups, dispatch_uid="accounts.sync_role_groups")
