from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import RedirectView

from .spa import spa_view

admin.site.site_header = "Warden · administración"
admin.site.site_title = "Warden"

urlpatterns = [
    path("django-admin", RedirectView.as_view(url="/django-admin/", permanent=False)),
    path("django-admin/", admin.site.urls),
    path("api/", include("warden.api_urls")),
    path("scim/v2/", include("access.scim_urls")),
    path("", include("servers.push_urls")),  # warden-agent metrics (/agent/v1/metrics)
    path("", include("logs.push_urls")),  # Loki push / OTLP logs / Warden agent files
    re_path(r"^(?P<path>.*)$", spa_view, name="spa"),
]
