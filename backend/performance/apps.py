from django.apps import AppConfig


class PerformanceConfig(AppConfig):
    name = "performance"
    verbose_name = "Rendimiento y trazas"

    def ready(self):
        from ingest.hooks import register_event_stored, register_item_handler
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from .ingestion import handle_span_item, handle_transaction_item, link_error_event
        from .jobs import retention
        from .models import RunScore, Span, Transaction, WebVitalSample

        register_item_handler("transaction", handle_transaction_item)
        register_item_handler("span", handle_span_item)
        register_event_stored(link_error_event)
        # Deleting a transaction cascades to its spans, tags, gen_ai spans, agent runs and N+1 samples.
        register_project_data("performance.transactions", Transaction, time_field="timestamp")
        register_project_data("performance.spans", Span, time_field="start_timestamp")
        register_project_data("performance.web_vitals", WebVitalSample, time_field="timestamp")
        register_project_data("performance.run_scores", RunScore, time_field="created_at")
        register_periodic("performance.retention", retention, every_seconds=3600)
