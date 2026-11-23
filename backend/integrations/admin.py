from django.contrib import admin

from .models import CodeMapping, ExternalIssue, Integration, Repository


@admin.register(Integration)
class IntegrationAdmin(admin.ModelAdmin):
    list_display = ("organization", "provider", "name", "status", "updated_at")
    list_filter = ("provider", "status")
    # Encrypted secrets are never shown or edited from the admin.
    exclude = ("secret_encrypted", "webhook_secret_encrypted")
    readonly_fields = ("webhook_id",)


@admin.register(Repository)
class RepositoryAdmin(admin.ModelAdmin):
    list_display = ("full_name", "organization", "provider", "default_branch")
    search_fields = ("full_name",)


@admin.register(CodeMapping)
class CodeMappingAdmin(admin.ModelAdmin):
    list_display = ("project", "repository", "stack_root", "source_root", "branch")


@admin.register(ExternalIssue)
class ExternalIssueAdmin(admin.ModelAdmin):
    list_display = ("key", "provider", "issue", "status", "closed", "created_at")
    list_filter = ("provider", "closed")
    raw_id_fields = ("issue",)
