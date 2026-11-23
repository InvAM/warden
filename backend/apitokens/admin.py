from django.contrib import admin

from .models import OrgAuthToken, UserApiToken


@admin.register(UserApiToken)
class UserApiTokenAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "token_last_chars", "created_at", "last_used_at", "expires_at")
    search_fields = ("name", "user__email")
    readonly_fields = ("token_hash", "token_last_chars", "created_at", "last_used_at")


@admin.register(OrgAuthToken)
class OrgAuthTokenAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "token_last_chars", "created_at", "last_used_at")
    search_fields = ("name", "organization__slug")
    readonly_fields = ("token_hash", "token_last_chars", "created_at", "last_used_at", "created_by")
