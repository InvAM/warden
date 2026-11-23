from django.contrib import admin

from .models import Activity, Event, GroupHash, Issue, IssueMail, SavedSearch


@admin.register(Issue)
class IssueAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "short_id", "status", "level", "times_seen", "last_seen")
    list_filter = ("status", "level", "project")
    search_fields = ("title", "culprit", "fingerprint")
    readonly_fields = ("fingerprint", "first_seen", "last_seen", "times_seen", "metadata")


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("event_id", "project", "issue", "level", "environment", "release", "timestamp")
    list_filter = ("level", "project", "environment")
    search_fields = ("event_id", "title")
    raw_id_fields = ("issue",)
    readonly_fields = ("received_at",)
    list_select_related = ("project", "issue")


# --- issues-workflow --------------------------------------------------------------------------


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("kind", "issue", "user", "created_at")
    list_filter = ("kind",)
    raw_id_fields = ("issue", "user")
    list_select_related = ("issue", "user")


@admin.register(GroupHash)
class GroupHashAdmin(admin.ModelAdmin):
    list_display = ("hash", "issue", "project", "created_at")
    search_fields = ("hash",)
    raw_id_fields = ("issue",)


@admin.register(SavedSearch)
class SavedSearchAdmin(admin.ModelAdmin):
    list_display = ("name", "query", "visibility", "organization", "project", "owner")
    list_filter = ("visibility",)
    raw_id_fields = ("owner",)


@admin.register(IssueMail)
class IssueMailAdmin(admin.ModelAdmin):
    list_display = ("kind", "subject", "status", "attempts", "created_at", "sent_at")
    list_filter = ("status", "kind")
    readonly_fields = ("last_error",)
