from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.audit.services import record_business_event

from . import services
from .forms import AccessChangeFormMixin, AdminLoginForm
from .models import User

# Rate-limit admin sign-in the same way as the public login.
admin.site.login_form = AdminLoginForm

# Fields only a superuser may change: they grant or remove privileges.
PRIVILEGE_FIELDS = ("role", "groups", "user_permissions", "email_verified")


# REG-03: Django's user forms turn a field named "username" into its UsernameField, which
# assumes the value is never empty. ClipCash usernames are optional (NULL), so these forms keep
# the model's own field; the model normalizes and validates it.
class UserAddForm(AdminUserCreationForm):
    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("email",)
        field_classes = {}


class UserEditForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"
        field_classes = {}


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    """
    Privilege rules for non-superuser staff:

    * may only add, change or delete MEMBER accounts;
    * new accounts are always MEMBERs; role, groups, permissions and email
      verification are read-only;
    * may not change their own account here.

    Nobody may delete their own account or the last active Super Administrator.
    """

    ordering = ("-date_joined",)
    add_form = UserAddForm
    form = UserEditForm

    list_display = (
        "email",
        "username",
        "role",
        "status",
        "email_verified",
        "is_staff",
        "is_active",
        "date_joined",
    )

    list_filter = (
        "role",
        "status",
        "email_verified",
        "is_staff",
        "is_active",
    )

    search_fields = ("email", "username", "phone_number", "first_name", "last_name")

    # Access flags are derived from role and status by the model.
    readonly_fields = (
        "id",
        "is_active",
        "is_staff",
        "is_superuser",
        "date_joined",
        "last_login",
        "updated_at",
    )

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Personal Information",
            {"fields": ("first_name", "last_name", "username", "phone_number")},
        ),
        (
            "ClipCash Account",
            {"fields": ("id", "role", "status", "email_verified")},
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        (
            "Important Dates",
            {
                "fields": (
                    "last_login",
                    "date_joined",
                    "updated_at",
                )
            },
        ),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "username",
                    "phone_number",
                    "password1",
                    "password2",
                    "role",
                    "status",
                ),
            },
        ),
    )

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            readonly += [field for field in PRIVILEGE_FIELDS if field not in readonly]
        return readonly

    def _may_manage(self, request, obj):
        if obj is None or request.user.is_superuser:
            return True
        return obj.role == User.Role.MEMBER and obj.pk != request.user.pk

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._may_manage(request, obj)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is None:
            return True
        if obj.pk == request.user.pk or obj.is_last_active_super_admin():
            return False
        return self._may_manage(request, obj)

    def get_actions(self, request):
        # Bulk delete bypasses per-object checks.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def get_form(self, request, obj=None, **kwargs):
        # Authorization is enforced in the form's clean(), not only by hiding fields.
        form_class = super().get_form(request, obj, **kwargs)
        return type(
            form_class.__name__,
            (AccessChangeFormMixin, form_class),
            {"actor": request.user},
        )

    def save_model(self, request, obj, form, change):
        if not change and not request.user.is_superuser:
            # Defence in depth: role is already read-only and validated.
            obj.role = User.Role.MEMBER
        old_role = getattr(obj, "_loaded_role", None)
        old_status = getattr(obj, "_loaded_status", None)
        super().save_model(request, obj, form, change)
        if change:
            services.log_access_change(request.user, obj, old_role=old_role, old_status=old_status)
        else:
            record_business_event(
                "account.created_by_staff",
                actor=request.user,
                target=obj,
                metadata={"role": obj.role, "status": obj.status},
            )

    def delete_model(self, request, obj):
        # Re-check under lock: concurrent deletions must not remove the last one.
        services.lock_active_super_admins()
        if obj.pk == request.user.pk or obj.is_last_active_super_admin():
            raise PermissionDenied
        # Recorded before deletion so the target snapshot is complete; the
        # admin delete view runs in one transaction, so both commit together.
        record_business_event(
            "account.deleted",
            actor=request.user,
            target=obj,
            metadata={"role": obj.role, "status": obj.status},
        )
        super().delete_model(request, obj)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        fields = sorted(set(form.changed_data) & {"groups", "user_permissions"})
        if fields:
            record_business_event("authorization.permissions.changed", actor=request.user,
                                  target=form.instance, metadata={"fields": fields})

    def user_change_password(self, request, id, form_url=""):
        with transaction.atomic():
            response = super().user_change_password(request, id, form_url)
            if request.method == "POST" and response.status_code == 302:
                target = self.get_object(request, id)
                if target is not None:
                    record_business_event("auth.password.changed", actor=request.user, target=target)
            return response


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin):
    """Groups carry permissions, so only superusers may view or edit them."""

    def has_module_permission(self, request):
        return request.user.is_superuser

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if form.changed_data:
            record_business_event("authorization.permissions.changed", actor=request.user,
                target=form.instance, metadata={"fields": sorted(form.changed_data)})

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
