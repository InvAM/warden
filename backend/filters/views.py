"""Web API for per-project inbound filters (members read, admin+ change)."""

import ipaddress
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from orgs.models import Role
from warden.api import get_project, int_param, iso

from .models import FilteredStat, FilterReason, InboundFilterConfig, LegacyBrowser

MAX_PATTERNS = 100
MAX_PATTERN_LENGTH = 200


def config_dict(config: InboundFilterConfig) -> dict:
    return {
        "browserExtensions": config.browser_extensions,
        "localhost": config.localhost,
        "webCrawlers": config.web_crawlers,
        "legacyBrowsers": config.legacy_browsers,
        "legacyBrowserList": list(config.legacy_browser_list or []),
        "errorMessages": list(config.error_messages or []),
        "releases": list(config.releases or []),
        "environments": list(config.environments or []),
        "blockedIps": list(config.blocked_ips or []),
        "updatedAt": iso(config.updated_at) if config.pk else None,
        "legacyBrowserChoices": [{"id": value, "label": label} for value, label in LegacyBrowser.choices],
    }


def _clean_patterns(values: list[str], what: str) -> list[str]:
    out = []
    for value in values:
        value = value.strip()
        if not value:
            continue
        if len(value) > MAX_PATTERN_LENGTH:
            raise serializers.ValidationError(f"Cada {what} admite hasta {MAX_PATTERN_LENGTH} caracteres.")
        if value not in out:
            out.append(value)
    return out


class PatternList(serializers.ListField):
    def __init__(self, what: str, **kwargs):
        self.what = what
        super().__init__(
            child=serializers.CharField(allow_blank=True, trim_whitespace=True, max_length=MAX_PATTERN_LENGTH),
            max_length=MAX_PATTERNS,
            allow_empty=True,
            required=False,
            **kwargs,
        )

    def to_internal_value(self, data):
        return _clean_patterns(super().to_internal_value(data), self.what)


class ConfigSerializer(serializers.Serializer):
    browserExtensions = serializers.BooleanField(required=False, source="browser_extensions")  # noqa: N815
    localhost = serializers.BooleanField(required=False)
    webCrawlers = serializers.BooleanField(required=False, source="web_crawlers")  # noqa: N815
    legacyBrowsers = serializers.BooleanField(required=False, source="legacy_browsers")  # noqa: N815
    legacyBrowserList = serializers.ListField(  # noqa: N815
        child=serializers.ChoiceField(choices=LegacyBrowser.values), required=False, source="legacy_browser_list"
    )
    errorMessages = PatternList("patrón de mensaje", source="error_messages")  # noqa: N815
    releases = PatternList("patrón de release")
    environments = PatternList("entorno")
    blockedIps = PatternList("IP", source="blocked_ips")  # noqa: N815

    def validate_blockedIps(self, values):  # noqa: N802
        out = []
        for value in values:
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError:
                raise serializers.ValidationError(f"IP o rango CIDR inválido: {value[:60]}") from None
            text = str(network.network_address) if network.num_addresses == 1 else str(network)
            if text not in out:
                out.append(text)
        return out

    def validate_legacyBrowserList(self, values):  # noqa: N802
        return [v for v in LegacyBrowser.values if v in set(values)]


def _config(project) -> InboundFilterConfig:
    return InboundFilterConfig.objects.filter(project=project).first() or InboundFilterConfig(
        project=project, legacy_browser_list=list(LegacyBrowser.values)
    )


class InboundFiltersView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        return Response(config_dict(_config(project_obj)))

    def put(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = ConfigSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        config = _config(project_obj)
        changed = sorted(f for f, v in serializer.validated_data.items() if getattr(config, f) != v)
        for field, value in serializer.validated_data.items():
            setattr(config, field, value)
        config.save()
        if changed:
            audit.log(
                request,
                membership.organization,
                "inbound_filters.update",
                target=project_obj,
                data={"changed": changed},
            )
        return Response(config_dict(config))

    patch = put


class InboundFilterStatsView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        days = int_param(request, "days", 30, 1, 90)
        today = timezone.now().date()
        since = today - timedelta(days=days - 1)
        rows = FilteredStat.objects.filter(project=project_obj, date__gte=since)
        by_reason = {reason: 0 for reason in FilterReason.values}
        for reason, total in rows.values_list("reason").annotate(total=Sum("count")).values_list("reason", "total"):
            by_reason[reason] = total
        per_day = dict(rows.values_list("date").annotate(total=Sum("count")).values_list("date", "total"))
        series = [
            {"date": (since + timedelta(days=i)).isoformat(), "count": per_day.get(since + timedelta(days=i), 0)}
            for i in range(days)
        ]
        return Response(
            {
                "days": days,
                "total": sum(by_reason.values()),
                "byReason": by_reason,
                "series": series,
                "reasons": [{"id": value, "label": label} for value, label in FilterReason.choices],
            }
        )
