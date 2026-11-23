from django.apps import AppConfig


class SymbolsConfig(AppConfig):
    name = "symbols"
    verbose_name = "Artefactos y símbolos"

    def ready(self):
        from ingest.hooks import register_event_enricher
        from warden.periodic import register_periodic

        from .processing import enrich_event
        from .services import cleanup_expired_chunks, cleanup_orphan_files

        register_event_enricher(enrich_event)
        register_periodic("symbols.cleanup_chunks", cleanup_expired_chunks, every_seconds=3600)
        register_periodic("symbols.cleanup_files", cleanup_orphan_files, every_seconds=24 * 3600)
