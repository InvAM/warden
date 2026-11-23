from django.apps import AppConfig


class ServersConfig(AppConfig):
    name = "servers"
    verbose_name = "Servidores"

    def ready(self):
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from . import jobs
        from .models import HourPoint, MinutePoint

        register_project_data("servers.minutes", MinutePoint, time_field="ts", project_field="series__project")
        register_project_data("servers.hours", HourPoint, time_field="ts", project_field="series__project")
        register_periodic("servers.alerts", jobs.evaluate_alerts, every_seconds=60)
        register_periodic("servers.notifications", jobs.send_notifications, every_seconds=5)
        register_periodic("servers.rollup", jobs.rollup, every_seconds=300)
        register_periodic("servers.retention", jobs.retention, every_seconds=3600)
