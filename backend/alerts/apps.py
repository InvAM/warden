from django.apps import AppConfig


class AlertsConfig(AppConfig):
    name = "alerts"
    verbose_name = "Alertas"

    def ready(self):
        from ingest.hooks import register_event_stored
        from warden.periodic import register_periodic

        from .metric import EVALUATE_EVERY_SECONDS, evaluate_metric_alerts
        from .rules import on_event_stored
        from .services import cleanup_alert_data

        register_event_stored(on_event_stored)
        register_periodic("alerts.metric_alerts", evaluate_metric_alerts, every_seconds=EVALUATE_EVERY_SECONDS)
        register_periodic("alerts.retention", cleanup_alert_data, every_seconds=3600)
