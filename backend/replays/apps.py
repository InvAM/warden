from django.apps import AppConfig


class ReplaysConfig(AppConfig):
    name = "replays"
    verbose_name = "Grabaciones de sesión"

    def ready(self):
        from ingest.hooks import register_event_enricher, register_event_stored, register_item_handler
        from warden.periodic import register_periodic
        from warden.retention import register_project_data

        from .ingestion import handle_replay_event, handle_replay_recording, handle_replay_video
        from .models import Replay, ReplaySegment
        from .services import add_replay_context, cleanup, link_error

        register_item_handler("replay_event", handle_replay_event)
        register_item_handler("replay_recording", handle_replay_recording)
        register_item_handler("replay_video", handle_replay_video)
        register_event_enricher(add_replay_context)
        register_event_stored(link_error)
        register_project_data("replays.replays", Replay, time_field="started_at")
        register_project_data("replays.segments", ReplaySegment, time_field="timestamp")
        register_periodic("replays.cleanup", cleanup, every_seconds=3600)
