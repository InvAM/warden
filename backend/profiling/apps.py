from django.apps import AppConfig


class ProfilingConfig(AppConfig):
    name = "profiling"
    verbose_name = "Profiling"

    def ready(self):
        from ingest.hooks import register_item_handler
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from . import jobs, signals  # noqa: F401 (signals registers the blob clean-up receiver)
        from .ingestion import handle_profile_chunk_item, handle_profile_item
        from .models import FunctionStat, Profile, TransactionStat

        register_item_handler("profile", handle_profile_item)
        register_item_handler("profile_chunk", handle_profile_chunk_item)
        # Per-project retention and purge-by-date (privacy feature). Deleting a Profile row removes its blob.
        register_project_data("profiling.profiles", Profile, time_field="timestamp")
        register_project_data("profiling.transaction_stats", TransactionStat, time_field="bucket")
        register_project_data("profiling.function_stats", FunctionStat, time_field="bucket")
        register_periodic("profiling.retention", jobs.retention, every_seconds=3600)
