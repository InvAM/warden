from django.apps import AppConfig


class ReleasesConfig(AppConfig):
    name = "releases"
    verbose_name = "Releases"

    def ready(self):
        from ingest.hooks import register_event_stored
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from .hooks import on_event_stored
        from .models import ReleaseRegression
        from .services import cleanup_old_regressions

        register_event_stored(on_event_stored)
        register_project_data("releases.regressions", ReleaseRegression, time_field="created_at")
        register_periodic("releases.cleanup_regressions", cleanup_old_regressions, every_seconds=24 * 3600)
