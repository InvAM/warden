from django.apps import AppConfig


class LogsConfig(AppConfig):
    name = "logs"
    verbose_name = "Logs"

    def ready(self):
        from ingest.hooks import register_item_handler
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from . import lookups
        from .ingestion import handle_log_item
        from .jobs import retention
        from .models import LogEntry

        lookups.register()
        register_item_handler("log", handle_log_item)
        register_project_data("logs.entries", LogEntry, time_field="timestamp")
        register_periodic("logs.retention", retention, every_seconds=600)
