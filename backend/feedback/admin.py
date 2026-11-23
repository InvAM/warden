from django.contrib import admin

from .models import UserFeedback


@admin.register(UserFeedback)
class UserFeedbackAdmin(admin.ModelAdmin):
    list_display = ("project", "email", "name", "source", "status", "issue", "created_at")
    list_filter = ("source", "status")
    search_fields = ("message", "email", "name", "event_id")
    raw_id_fields = ("project", "issue")
