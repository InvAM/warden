from django.contrib import admin

from .models import AuditLogEntry, PlatformRole, SamlConfig, ScimConfig, ScimIdentity


@admin.register(AuditLogEntry)
class AuditLogEntryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "organization", "action", "actor_label", "target_type", "target_label", "ip")
    list_filter = ("action",)
    search_fields = ("actor_label", "target_label", "organization__name")
    readonly_fields = [f.name for f in AuditLogEntry._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    # Append-only: only the retention job removes entries.
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PlatformRole)
class PlatformRoleAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "granted_at", "granted_by")
    readonly_fields = ("user", "role", "granted_at", "granted_by")

    # Granted with `manage.py warden_platform_role` (audited), never from the admin site.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SamlConfig)
class SamlConfigAdmin(admin.ModelAdmin):
    list_display = ("organization", "enabled", "require_sso", "idp_entity_id", "updated_at")


@admin.register(ScimConfig)
class ScimConfigAdmin(admin.ModelAdmin):
    list_display = ("organization", "token_hint", "token_created_at", "last_used_at")
    readonly_fields = ("token_hash", "token_hint", "token_created_at", "last_used_at")


@admin.register(ScimIdentity)
class ScimIdentityAdmin(admin.ModelAdmin):
    list_display = ("user", "organization", "external_id", "created_at")
    search_fields = ("user__email", "external_id")
