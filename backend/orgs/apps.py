from django.apps import AppConfig


class OrgsConfig(AppConfig):
    name = "orgs"
    verbose_name = "Organizaciones y proyectos"

    def ready(self):
        from . import signals  # noqa: F401
