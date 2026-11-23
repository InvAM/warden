"""Registry of per-project data, used for per-project retention and purge-by-date.

Feature apps register, from `AppConfig.ready()`, every model that stores project data with a timestamp:

    register_project_data("performance.transactions", Transaction, time_field="timestamp")

`project_field` is the lookup from the model to its `orgs.Project` ("project" by default, or a path such as
"monitor__project"). The privacy feature deletes registered rows older than a project's retention window and
in a date range on request; each feature keeps its own global cleanup job for `EVENT_RETENTION_DAYS`.
Rows must be safe to delete independently (cascade children, or clean up orphans in the feature's own job).
"""

from dataclasses import dataclass

from django.db import models


@dataclass(frozen=True)
class ProjectData:
    name: str
    model: type[models.Model]
    time_field: str
    project_field: str = "project"

    def for_project(self, project) -> models.QuerySet:
        return self.model.objects.filter(**{self.project_field: project})


_kinds: dict[str, ProjectData] = {}


def register_project_data(
    name: str, model: type[models.Model], time_field: str, project_field: str = "project"
) -> None:
    _kinds[name] = ProjectData(name, model, time_field, project_field)


def project_data() -> list[ProjectData]:
    return list(_kinds.values())
