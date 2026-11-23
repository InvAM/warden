from django.apps import AppConfig


class FiltersConfig(AppConfig):
    name = "filters"
    verbose_name = "Filtros de entrada"

    def ready(self):
        from ingest.hooks import register_event_filter
        from warden.periodic import register_periodic

        from .inbound import inbound_filter
        from .services import cleanup_stats

        register_event_filter(inbound_filter)
        register_periodic("filters.retention", cleanup_stats, every_seconds=3600)
