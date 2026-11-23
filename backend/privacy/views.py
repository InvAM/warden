"""Web API of the privacy feature (members read, admin+ change). See docs/features/privacy.md."""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.platform import check_retention, require_platform_admin
from orgs.models import Role, role_at_least
from warden.api import bad_request, get_project, int_param, iso

from . import jobs, services
from .models import DEFAULT_DENYLIST, PrivacySettings, PurgeJob, ScrubStat
from .rules import (
    MAX_CUSTOM_RULES,
    MAX_DENYLIST,
    MAX_PATTERN_LENGTH,
    RULE_LABELS,
    RuleError,
    compile_ruleset,
    validate_custom_rules,
    validate_denylist,
)
from .scrubber import Scrubber, ScrubTimeout

MAX_TEST_TEXT = 10_000
MAX_PURGES_LISTED = 50

# camelCase API name -> model field, for the boolean rules.
TOGGLES = {
    "scrubEmails": "scrub_emails",
    "scrubCards": "scrub_cards",
    "scrubPhones": "scrub_phones",
    "scrubRuc": "scrub_ruc",
    "scrubDni": "scrub_dni",
    "scrubIpAddresses": "scrub_ip_addresses",
    "scrubUserFields": "scrub_user_fields",
    "scrubDenylist": "scrub_denylist",
}


def settings_dict(config: PrivacySettings, can_edit: bool) -> dict:
    max_days = settings.EVENT_RETENTION_DAYS
    return {
        **{name: getattr(config, field) for name, field in TOGGLES.items()},
        "denylist": list(config.denylist or []),
        "customRules": list(config.custom_rules or []),
        "retentionDays": config.retention_days,
        "effectiveRetentionDays": services.effective_retention_days(config),
        "maxRetentionDays": max_days,
        "defaultDenylist": list(DEFAULT_DENYLIST),
        "limits": {
            "maxCustomRules": MAX_CUSTOM_RULES,
            "maxPatternLength": MAX_PATTERN_LENGTH,
            "maxDenylist": MAX_DENYLIST,
            "maxTestText": MAX_TEST_TEXT,
        },
        "dataKinds": [jobs.kind_info(kind) for kind in jobs.kinds_by_name().values()],
        "updatedAt": iso(config.updated_at) if config.pk else None,
        "canEdit": can_edit,
    }


def apply_input(config: PrivacySettings, data) -> list[str]:
    """Validate a (partial) settings payload into `config`. Returns the changed field names."""
    if not isinstance(data, dict):
        raise bad_request("Cuerpo inválido.")
    changed = []
    for name, field in TOGGLES.items():
        if name in data:
            value = data[name]
            if not isinstance(value, bool):
                raise bad_request(f"`{name}` debe ser verdadero o falso.")
            if getattr(config, field) != value:
                changed.append(field)
            setattr(config, field, value)
    try:
        if "denylist" in data:
            value = validate_denylist(data["denylist"])
            if value != list(config.denylist or []):
                changed.append("denylist")
            config.denylist = value
        if "customRules" in data:
            value = validate_custom_rules(data["customRules"])
            if value != list(config.custom_rules or []):
                changed.append("custom_rules")
            config.custom_rules = value
    except RuleError as exc:
        raise bad_request(str(exc)) from None
    if "retentionDays" in data:
        value = data["retentionDays"]
        max_days = settings.EVENT_RETENTION_DAYS
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= max_days):
            raise bad_request(
                f"La retención debe estar entre 1 y {max_days} días (o vacía para usar el máximo global)."
            )
        if value == max_days:
            value = None
        if value != config.retention_days:
            changed.append("retention_days")
        config.retention_days = value
    return changed


def _can_edit(membership) -> bool:
    return role_at_least(membership.role, Role.ADMIN)


class PrivacySettingsView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        return Response(settings_dict(services.settings_for(project_obj), _can_edit(membership)))

    def put(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        with transaction.atomic():
            config, _ = PrivacySettings.objects.select_for_update().get_or_create(project=project_obj)
            changed = apply_input(config, request.data)
            if "retention_days" in changed:
                default_days = settings.EVENT_RETENTION_DAYS
                check_retention(request, membership.organization, config.retention_days, default_days, "eventos")
            config.save()
        services.forget(project_obj.pk)
        if changed:
            data = {"changed": sorted(changed)}
            if "retention_days" in changed:
                data["retentionDays"] = config.retention_days
            audit.log(request, membership.organization, "privacy.update", target=project_obj, data=data)
        return Response(settings_dict(config, True))

    patch = put


class PrivacyTestView(APIView):
    """Scrub a sample text with the saved rules, or with unsaved `settings` (admin+), for the "Probar" box."""

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        body = request.data if isinstance(request.data, dict) else {}
        text = body.get("text")
        if not isinstance(text, str):
            raise bad_request("Escribe un texto de prueba.")
        if len(text) > MAX_TEST_TEXT:
            raise bad_request(f"El texto de prueba admite hasta {MAX_TEST_TEXT} caracteres.")
        config = services.settings_for(project_obj)
        overrides = body.get("settings")
        if overrides is not None:
            if not _can_edit(membership):
                raise PermissionDenied("No tienes permiso para realizar esta acción.")
            apply_input(config, overrides)  # validated, never saved
        try:
            ruleset = compile_ruleset(config)
        except RuleError as exc:
            raise bad_request(str(exc)) from None
        scrubber = Scrubber(ruleset, budget=1.0)
        try:
            result = scrubber.text(text)
        except (ScrubTimeout, TimeoutError):
            raise bad_request(
                "Las reglas tardaron demasiado con este texto: en la ingesta el evento se descartaría."
            ) from None
        names = {
            f"custom:{r.get('id') or ''}": r.get("name") or "" for r in config.custom_rules or [] if isinstance(r, dict)
        }
        matches = [
            {"rule": rule, "label": names.get(rule) or RULE_LABELS.get(rule, rule), "count": n}
            for rule, n in sorted(scrubber.counts.items(), key=lambda item: -item[1])
        ]
        return Response({"result": result, "matches": matches, "total": sum(scrubber.counts.values())})


class PrivacyStatsView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        days = int_param(request, "days", 30, 1, 90)
        today = timezone.now().date()
        since = today - timedelta(days=days - 1)
        rows = ScrubStat.objects.filter(project=project_obj, date__gte=since)
        by_rule = dict(rows.values_list("rule").annotate(total=Sum("count")).values_list("rule", "total"))
        per_day = dict(rows.values_list("date").annotate(total=Sum("count")).values_list("date", "total"))
        config = services.settings_for(project_obj)
        names = {
            f"custom:{r.get('id') or ''}": r.get("name") or "" for r in config.custom_rules or [] if isinstance(r, dict)
        }
        rules = [{"id": rule, "label": label} for rule, label in RULE_LABELS.items()]
        rules += [{"id": rule, "label": name} for rule, name in names.items()]
        known = {r["id"] for r in rules}
        rules += [{"id": rule, "label": "Regla eliminada"} for rule in sorted(by_rule) if rule not in known]
        return Response(
            {
                "days": days,
                "total": sum(by_rule.values()),
                "byRule": by_rule,
                "series": [
                    {
                        "date": (since + timedelta(days=i)).isoformat(),
                        "count": per_day.get(since + timedelta(days=i), 0),
                    }
                    for i in range(days)
                ],
                "rules": rules,
            }
        )


# --- purge jobs -------------------------------------------------------------------------------


def job_dict(job: PurgeJob) -> dict:
    user = job.requested_by
    return {
        "id": job.pk,
        "status": job.status,
        "from": iso(job.date_from),
        "to": iso(job.date_to),
        "environment": job.environment or None,
        "kinds": list(job.kinds or []),
        "eraseUser": job.erase_user,
        "userId": job.user_id or None,
        "counts": dict(job.counts or {}),
        "total": sum(v for k, v in (job.counts or {}).items() if k != "issues"),
        "error": job.error or None,
        "requestedBy": {"id": user.pk, "email": user.email, "name": user.name} if user else None,
        "createdAt": iso(job.created_at),
        "startedAt": iso(job.started_at),
        "finishedAt": iso(job.finished_at),
    }


class PurgeInput(serializers.Serializer):
    # `from` is a Python keyword: declared below via fields mapping.
    to = serializers.DateTimeField()
    environment = serializers.CharField(required=False, allow_blank=True, max_length=64, default="")
    kinds = serializers.ListField(child=serializers.CharField(max_length=100), required=False, default=list)
    userId = serializers.CharField(required=False, allow_blank=True, max_length=200, default="")  # noqa: N815
    confirm = serializers.CharField(allow_blank=True)

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.DateTimeField()
        return fields


class PurgeListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        jobs_qs = PurgeJob.objects.filter(project=project_obj).select_related("requested_by")[:MAX_PURGES_LISTED]
        return Response({"results": [job_dict(job) for job in jobs_qs]})

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        require_platform_admin(request, "purgar datos")
        serializer = PurgeInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["confirm"].strip() != project_obj.slug:
            raise bad_request("Para confirmar escribe el identificador (slug) del proyecto.")
        date_from, date_to = data["from"], data["to"]
        if date_from >= date_to:
            raise bad_request("La fecha «desde» debe ser anterior a «hasta».")
        known = jobs.kinds_by_name()
        kinds = []
        for name in data["kinds"]:
            if name not in known:
                raise bad_request(f"Tipo de dato desconocido: {name[:60]}")
            if name not in kinds:
                kinds.append(name)
        if len(kinds) == len(known):
            kinds = []
        user_id = data["userId"].strip()
        if user_id and kinds and jobs.EVENTS_KIND not in kinds:
            raise bad_request("Borrar un usuario sólo aplica a eventos de error: incluye «Eventos de error».")
        job = PurgeJob.objects.create(
            project=project_obj,
            requested_by=request.user,
            date_from=date_from,
            date_to=date_to,
            environment=data["environment"].strip(),
            kinds=kinds,
            user_id=user_id,
            erase_user=bool(user_id),
        )
        audit.log(
            request,
            membership.organization,
            "privacy.purge",
            target=project_obj,
            data={
                "job": job.pk,
                "from": iso(date_from),
                "to": iso(date_to),
                "environment": job.environment or None,
                "kinds": kinds or "all",
                "eraseUser": job.erase_user,
            },
        )
        return Response(job_dict(job), status=status.HTTP_201_CREATED)


class PurgeDetailView(APIView):
    def get(self, request, org, project, job_id):
        _, project_obj = get_project(request, org, project)
        job = PurgeJob.objects.filter(project=project_obj, pk=job_id).select_related("requested_by").first()
        if job is None:
            raise NotFound("Purga no encontrada.")
        return Response(job_dict(job))
