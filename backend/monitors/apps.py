from django.apps import AppConfig


class MonitorsConfig(AppConfig):
    name = "monitors"
    verbose_name = "Monitores (cron y uptime)"

    def ready(self):
        from ingest.hooks import register_item_handler
        from warden.periodic import register_periodic

        from . import jobs
        from .ingestion import handle_checkin_item

        register_item_handler("check_in", handle_checkin_item)
        register_periodic("monitors.crons", jobs.check_crons, every_seconds=20)
        register_periodic("monitors.uptime", jobs.run_uptime, every_seconds=10)
        register_periodic("monitors.notifications", jobs.send_notifications, every_seconds=5)
        register_periodic("monitors.retention", jobs.retention, every_seconds=6 * 3600)
