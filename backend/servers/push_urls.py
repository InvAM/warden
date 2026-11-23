"""Root-level route of the agent's metrics (`/agent/v1/metrics`), included from `warden/urls.py` before the agent
files (`/agent/<name>`) and the SPA."""

from django.urls import re_path

from . import push

urlpatterns = [
    re_path(r"^agent/v1/metrics/?$", push.metrics_push_view, name="agent-metrics"),
]
