from django.apps import AppConfig


class PrivacyConfig(AppConfig):
    name = "privacy"
    verbose_name = "Privacidad"

    def ready(self):
        from ingest.hooks import register_payload_scrubber
        from warden.periodic import register_periodic

        from . import jobs
        from .services import scrub_payload

        register_payload_scrubber(scrub_payload)
        jobs.register_data_kinds()
        register_periodic("privacy.retention", jobs.retention_job, every_seconds=3600)
        register_periodic("privacy.purges", jobs.purge_job, every_seconds=10)
