"""Root-level routes (`/loki/...`, `/otlp/...`, `/agent/...`), included from `warden/urls.py` before the SPA."""

from django.urls import re_path

from . import agent_files, push

urlpatterns = [
    re_path(r"^loki/api/v1/push/?$", push.loki_push_view, name="loki-push"),
    re_path(r"^loki/ready/?$", push.loki_ready_view, name="loki-ready"),
    re_path(r"^loki/api/v1/status/buildinfo/?$", push.loki_ready_view, name="loki-buildinfo"),
    re_path(r"^otlp/v1/logs/?$", push.otlp_logs_view, name="otlp-logs"),
    # Warden agent (log shipper for servers): script, example config and systemd unit as public plain text.
    re_path(r"^agent/(?P<name>[-a-zA-Z0-9_.]+)$", agent_files.agent_file_view, name="agent-file"),
]
