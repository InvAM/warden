from django.apps import AppConfig


class IssuesConfig(AppConfig):
    name = "issues"
    verbose_name = "Issues y eventos"

    def ready(self):
        from ingest.hooks import register_event_stored
        from warden.periodic import register_periodic

        from . import mail, signals, workflow  # noqa: F401 - signals registers receivers

        register_event_stored(workflow.on_event_stored)
        register_periodic("issues.send_mail", mail.send_pending, every_seconds=30)
