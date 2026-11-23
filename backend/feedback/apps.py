from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    name = "feedback"
    verbose_name = "Feedback de usuarios"

    def ready(self):
        from ingest.hooks import register_event_stored, register_item_handler
        from warden.periodic import register_periodic

        from .handlers import handle_feedback, handle_user_report
        from .services import cleanup, link_stored_event

        register_item_handler("feedback", handle_feedback)
        register_item_handler("user_report", handle_user_report)
        register_event_stored(link_stored_event)
        register_periodic("feedback.cleanup", cleanup, every_seconds=3600)
