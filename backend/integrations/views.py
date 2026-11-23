"""Web API (session auth) for integrations. Admins+ configure; every member can use them (create/link
external issues, read repositories and code mappings)."""

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from issues import quality
from issues.models import Event, Issue
from orgs.models import Role
from warden.api import Conflict, bad_request, get_membership, get_project, iso, no_content

from . import clients
from .clients import GitHubClient, JiraClient, ProviderError
from .codemapping import MAX_FRAMES, ordered_mappings, resolve_frame
from .models import CodeMapping, ExternalIssue, Integration, Provider, Repository
from .services import (
    api_error,
    apply_info,
    call,
    get_integration,
    github_client,
    jira_allow_any_host,
    jira_client,
    refresh_stale,
)
from .summary import build_prefill

# --- serialization ----------------------------------------------------------------------------


def webhook_url(integration: Integration) -> str:
    return f"{settings.WARDEN_PUBLIC_URL}/api/integrations/github/webhook/{integration.webhook_id}"


def integration_dict(integration: Integration, admin: bool) -> dict:
    config = integration.config or {}
    data = {
        "id": integration.pk,
        "provider": integration.provider,
        "name": integration.name,
        "status": integration.status,
        "lastError": integration.last_error or None,
        "createdAt": iso(integration.created_at),
        "updatedAt": iso(integration.updated_at),
        "createdBy": integration.created_by.email if integration.created_by else None,
    }
    if integration.provider == Provider.GITHUB:
        data["config"] = {"login": config.get("login"), "auth": config.get("auth", "pat")}
        if admin:
            data["webhookUrl"] = webhook_url(integration)
            data["hasWebhookSecret"] = bool(integration.webhook_secret_encrypted)
    else:
        data["config"] = {"siteUrl": config.get("siteUrl"), "email": config.get("email")}
    return data


def repository_dict(repo: Repository) -> dict:
    return {
        "id": repo.pk,
        "provider": repo.provider,
        "fullName": repo.full_name,
        "url": repo.url,
        "defaultBranch": repo.default_branch,
        "private": repo.private,
        "projects": sorted(p.slug for p in repo.projects.all()),
        "createdAt": iso(repo.created_at),
    }


def mapping_dict(mapping: CodeMapping) -> dict:
    return {
        "id": mapping.pk,
        "repository": {"id": mapping.repository_id, "fullName": mapping.repository.full_name},
        "stackRoot": mapping.stack_root,
        "sourceRoot": mapping.source_root,
        "branch": mapping.branch,
        "createdAt": iso(mapping.created_at),
    }


def external_dict(link: ExternalIssue) -> dict:
    return {
        "id": link.pk,
        "provider": link.provider,
        "key": link.key,
        "title": link.title,
        "url": link.url,
        "repo": link.repo or None,
        "status": link.status or None,
        "closed": link.closed,
        "statusCheckedAt": iso(link.status_checked_at),
        "createdAt": iso(link.created_at),
        "createdBy": link.created_by.email if link.created_by else None,
        "connected": link.integration_id is not None,
    }


# --- organization integrations ----------------------------------------------------------------


class IntegrationListView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        admin = membership.role in (Role.ADMIN, Role.OWNER)
        integrations = Integration.objects.filter(organization=membership.organization).select_related("created_by")
        return Response([integration_dict(i, admin) for i in integrations.order_by("provider")])


class GitHubConnectSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=500, trim_whitespace=True)
    auth = serializers.ChoiceField(choices=["pat", "app"], default="pat")


class JiraConnectSerializer(serializers.Serializer):
    siteUrl = serializers.CharField(max_length=300, trim_whitespace=True)  # noqa: N815
    email = serializers.EmailField(max_length=254)
    apiToken = serializers.CharField(max_length=500, trim_whitespace=True)  # noqa: N815


def _upsert(organization, provider: str, user, name: str, config: dict, secret: str) -> tuple[Integration, bool]:
    integration = Integration.objects.filter(organization=organization, provider=provider).first()
    created = integration is None
    if created:
        integration = Integration(organization=organization, provider=provider, created_by=user)
    integration.name = name[:200]
    integration.config = config
    integration.secret = secret
    integration.status = "active"
    integration.last_error = ""
    return integration, created


class GitHubConnectView(APIView):
    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = GitHubConnectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        token, auth = serializer.validated_data["token"], serializer.validated_data["auth"]
        try:
            account = GitHubClient(token, auth=auth).validate()
        except ProviderError as exc:
            raise api_error(exc if exc.status not in (401, 403) else ProviderError(exc.detail, 400)) from None
        integration, created = _upsert(
            membership.organization,
            Provider.GITHUB,
            request.user,
            f"GitHub · {account['login']}",
            {"login": account["login"], "auth": auth, "accountType": account["accountType"]},
            token,
        )
        secret = integration.new_webhook_secret() if not integration.webhook_secret_encrypted else None
        integration.save()
        data = integration_dict(integration, admin=True)
        if secret:
            data["webhookSecret"] = secret  # shown once, to configure the GitHub webhook
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class JiraConnectView(APIView):
    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = JiraConnectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            site = clients.normalize_jira_site(data["siteUrl"], jira_allow_any_host())
            account = JiraClient(site, data["email"], data["apiToken"]).validate()
        except ProviderError as exc:
            raise api_error(exc if exc.status not in (401, 403) else ProviderError(exc.detail, 400)) from None
        host = site.split("://", 1)[1]
        integration, created = _upsert(
            membership.organization,
            Provider.JIRA,
            request.user,
            f"Jira · {host}",
            {"siteUrl": site, "email": data["email"].lower(), "accountName": account["name"]},
            data["apiToken"],
        )
        integration.save()
        return Response(
            integration_dict(integration, admin=True), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK
        )


def _org_integration(request, org, integration_id, min_role=Role.MEMBER) -> tuple:
    membership = get_membership(request, org, min_role)
    integration = Integration.objects.filter(organization=membership.organization, pk=integration_id).first()
    if integration is None:
        raise exceptions.NotFound("Integración no encontrada.")
    return membership, integration


class IntegrationDetailView(APIView):
    def delete(self, request, org, integration_id):
        _, integration = _org_integration(request, org, integration_id, Role.ADMIN)
        integration.delete()
        return no_content()


class WebhookSecretView(APIView):
    def post(self, request, org, integration_id):
        _, integration = _org_integration(request, org, integration_id, Role.ADMIN)
        if integration.provider != Provider.GITHUB:
            raise bad_request("Sólo GitHub usa webhooks.")
        secret = integration.new_webhook_secret()
        integration.save(update_fields=["webhook_secret_encrypted", "updated_at"])
        return Response({"webhookUrl": webhook_url(integration), "webhookSecret": secret})


# --- GitHub repositories ----------------------------------------------------------------------


class GitHubRemoteReposView(APIView):
    """Repositories the token can see (to add them to the organization)."""

    def get(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        integration = get_integration(membership.organization, Provider.GITHUB)
        repos = call(integration, github_client(integration).list_repos)
        added = set(Repository.objects.filter(integration=integration).values_list("full_name", flat=True))
        query = (request.query_params.get("query") or "").strip().lower()
        if query:
            repos = [r for r in repos if query in r["fullName"].lower()]
        return Response([{**r, "added": r["fullName"] in added} for r in repos[:300]])


class RepositoryCreateSerializer(serializers.Serializer):
    fullName = serializers.CharField(max_length=200, trim_whitespace=True)  # noqa: N815


class RepositoryListView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        repos = Repository.objects.filter(organization=membership.organization).prefetch_related("projects")
        return Response([repository_dict(r) for r in repos])

    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = RepositoryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        integration = get_integration(membership.organization, Provider.GITHUB)
        full_name = serializer.validated_data["fullName"]
        if not clients.valid_repo_name(full_name):
            raise bad_request("Nombre de repositorio inválido (usa owner/nombre).")
        info = call(integration, github_client(integration).get_repo, full_name)
        if Repository.objects.filter(integration=integration, full_name=info["fullName"]).exists():
            raise Conflict("El repositorio ya está agregado.")
        repo = Repository.objects.create(
            organization=membership.organization,
            integration=integration,
            provider=Provider.GITHUB,
            full_name=info["fullName"],
            external_id=info["externalId"],
            url=info["url"],
            default_branch=info["defaultBranch"],
            private=info["private"],
        )
        return Response(repository_dict(repo), status=status.HTTP_201_CREATED)


def _org_repo(organization, repo_id) -> Repository:
    repo = Repository.objects.filter(organization=organization, pk=repo_id).select_related("integration").first()
    if repo is None:
        raise exceptions.NotFound("Repositorio no encontrado.")
    return repo


class RepositoryDetailView(APIView):
    def delete(self, request, org, repo_id):
        membership = get_membership(request, org, Role.ADMIN)
        _org_repo(membership.organization, repo_id).delete()
        return no_content()


class RepositoryMetaView(APIView):
    """Labels and assignable users of a repository (for the "create GitHub issue" form)."""

    def get(self, request, org, repo_id):
        membership = get_membership(request, org)
        repo = _org_repo(membership.organization, repo_id)
        client = github_client(repo.integration)
        labels = call(repo.integration, client.list_labels, repo.full_name)
        assignees = call(repo.integration, client.list_assignees, repo.full_name)
        return Response({"labels": labels, "assignees": assignees})


# --- Jira metadata ----------------------------------------------------------------------------


class JiraProjectsView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        integration = get_integration(membership.organization, Provider.JIRA)
        return Response(call(integration, jira_client(integration).list_projects))


class JiraIssueTypesView(APIView):
    def get(self, request, org, project_key):
        membership = get_membership(request, org)
        integration = get_integration(membership.organization, Provider.JIRA)
        types = call(integration, jira_client(integration).list_issue_types, project_key)
        return Response([t for t in types if not t["subtask"]])


# --- project repositories and code mappings ---------------------------------------------------


class ProjectRepositoriesView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        return Response([repository_dict(r) for r in project_obj.repositories.prefetch_related("projects")])

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        repo_id = request.data.get("repositoryId") if isinstance(request.data, dict) else None
        if not isinstance(repo_id, int):
            raise bad_request("Falta `repositoryId`.")
        repo = _org_repo(project_obj.organization, repo_id)
        repo.projects.add(project_obj)
        return Response(repository_dict(repo), status=status.HTTP_201_CREATED)


class ProjectRepositoryDetailView(APIView):
    def delete(self, request, org, project, repo_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        repo = _org_repo(project_obj.organization, repo_id)
        repo.projects.remove(project_obj)
        CodeMapping.objects.filter(project=project_obj, repository=repo).delete()
        return no_content()


class CodeMappingSerializer(serializers.Serializer):
    repositoryId = serializers.IntegerField(min_value=1)  # noqa: N815
    stackRoot = serializers.CharField(max_length=300, allow_blank=True, trim_whitespace=True, default="")  # noqa: N815
    sourceRoot = serializers.CharField(max_length=300, allow_blank=True, trim_whitespace=True, default="")  # noqa: N815
    branch = serializers.CharField(max_length=200, allow_blank=True, trim_whitespace=True, default="")

    def validate_sourceRoot(self, value):  # noqa: N802
        value = value.replace("\\", "/").strip("/")
        if ".." in value.split("/") or "://" in value:
            raise serializers.ValidationError("La ruta en el repositorio no es válida.")
        return value

    def validate_branch(self, value):
        if value and (".." in value or value.startswith("/") or any(c in value for c in " ~^:?*[\\")):
            raise serializers.ValidationError("Nombre de rama inválido.")
        return value


def _save_mapping(project_obj, mapping: CodeMapping, data: dict) -> CodeMapping:
    repo = _org_repo(project_obj.organization, data["repositoryId"])
    mapping.repository = repo
    mapping.stack_root = data["stackRoot"]
    mapping.source_root = data["sourceRoot"]
    mapping.branch = data["branch"] or repo.default_branch
    try:
        with transaction.atomic():
            mapping.save()
    except IntegrityError:
        raise Conflict("Ya existe un code mapping con esa raíz para ese repositorio.") from None
    repo.projects.add(project_obj)  # mapping a repo implies linking it to the project
    return mapping


class CodeMappingListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        mappings = CodeMapping.objects.filter(project=project_obj).select_related("repository")
        return Response([mapping_dict(m) for m in mappings])

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = CodeMappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mapping = _save_mapping(project_obj, CodeMapping(project=project_obj), serializer.validated_data)
        return Response(mapping_dict(mapping), status=status.HTTP_201_CREATED)


class CodeMappingDetailView(APIView):
    def _mapping(self, project_obj, mapping_id) -> CodeMapping:
        mapping = CodeMapping.objects.filter(project=project_obj, pk=mapping_id).select_related("repository").first()
        if mapping is None:
            raise exceptions.NotFound("Code mapping no encontrado.")
        return mapping

    def put(self, request, org, project, mapping_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        mapping = self._mapping(project_obj, mapping_id)
        serializer = CodeMappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(mapping_dict(_save_mapping(project_obj, mapping, serializer.validated_data)))

    def delete(self, request, org, project, mapping_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        self._mapping(project_obj, mapping_id).delete()
        return no_content()


class CodeMappingResolveView(APIView):
    """`POST {frames: [{filename, absPath, lineno, inApp}]}` -> `{links: [link | null]}` in the same order."""

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        frames = request.data.get("frames") if isinstance(request.data, dict) else None
        if not isinstance(frames, list) or len(frames) > MAX_FRAMES:
            raise bad_request(f"`frames` debe ser una lista de hasta {MAX_FRAMES} elementos.")
        mappings = ordered_mappings(project_obj)
        links = []
        for frame in frames:
            if not isinstance(frame, dict) or not mappings:
                links.append(None)
                continue
            links.append(
                resolve_frame(
                    mappings,
                    {
                        "filename": frame.get("filename"),
                        "abs_path": frame.get("absPath"),
                        "lineno": frame.get("lineno"),
                        "in_app": frame.get("inApp"),
                    },
                )
            )
        return Response({"links": links})


QUALITY_CACHE_SECONDS = 1800
QUALITY_MAX_FILES = 3


class CodeQualityView(APIView):
    """`GET ?eventId=` -> quality suggestions that need the real file, read from the linked GitHub repository
    through the project's code mappings (top in-app frames, innermost first). `{available, reason?, files,
    suggestions}`; `available` is false when no mapping matches, so the UI can say how to enable it."""

    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        event_id = (request.query_params.get("eventId") or "").replace("-", "").lower()
        event = Event.objects.filter(project=project_obj, event_id=event_id).first()
        if event is None:
            raise exceptions.NotFound("Evento no encontrado.")
        mappings = ordered_mappings(project_obj)
        if not mappings:
            return Response({"available": False, "reason": "no_mapping", "files": [], "suggestions": []})
        frames = [f for f in reversed(quality._frames(event.data or {})) if f.get("in_app") is not False]
        seen: dict[tuple, tuple[dict, dict]] = {}
        for frame in frames:
            link = resolve_frame(mappings, frame)
            if link and link["provider"] == Provider.GITHUB:
                seen.setdefault((link["repository"], link["branch"], link["path"]), (link, frame))
            if len(seen) >= QUALITY_MAX_FILES:
                break
        if not seen:
            return Response({"available": False, "reason": "no_match", "files": [], "suggestions": []})
        files, suggestions = [], []
        for (repo_name, branch, path), (link, frame) in seen.items():
            key = f"code-quality:{project_obj.organization_id}:{repo_name}:{branch}:{path}"
            text = cache.get(key)
            if text is None:
                mapping = next(m for m in mappings if m.pk == link["mappingId"])
                try:
                    text = github_client(mapping.repository.integration).get_file(repo_name, path, branch) or ""
                except ProviderError:
                    text = ""
                cache.set(key, text, QUALITY_CACHE_SECONDS)
            if not text:
                continue
            files.append({"path": path, "repository": repo_name, "lines": len(text.splitlines()), "url": link["url"]})
            for item in quality.source_suggestions(text, path, frame.get("lineno")):
                suggestions.append({**item, "url": link["url"], "repository": repo_name})
        return Response({"available": True, "files": files, "suggestions": suggestions})


# --- external issues --------------------------------------------------------------------------


def _issue(project_obj, issue_id) -> Issue:
    issue = Issue.objects.filter(project=project_obj, pk=issue_id).select_related("project__organization").first()
    if issue is None:
        raise exceptions.NotFound("Issue no encontrado.")
    return issue


class ExternalIssueSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=Provider.values)
    action = serializers.ChoiceField(choices=["create", "link"])
    # create
    title = serializers.CharField(max_length=255, required=False, trim_whitespace=True)
    body = serializers.CharField(max_length=60000, required=False, allow_blank=True, trim_whitespace=False)
    repositoryId = serializers.IntegerField(min_value=1, required=False)  # noqa: N815
    labels = serializers.ListField(child=serializers.CharField(max_length=100), max_length=20, default=list)
    assignee = serializers.CharField(max_length=100, required=False, allow_blank=True)
    projectKey = serializers.CharField(max_length=50, required=False)  # noqa: N815
    issueTypeId = serializers.CharField(max_length=30, required=False)  # noqa: N815
    # link
    reference = serializers.CharField(max_length=500, required=False, trim_whitespace=True)


class ExternalIssueListView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _issue(project_obj, issue_id)
        links = list(issue.external_issues.select_related("integration", "created_by"))
        if request.query_params.get("refresh") in ("1", "true"):
            refresh_stale(links)
        return Response([external_dict(link) for link in links])

    def post(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _issue(project_obj, issue_id)
        serializer = ExternalIssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        integration = get_integration(project_obj.organization, data["provider"])
        if data["provider"] == Provider.GITHUB:
            info = self._github(project_obj, issue, integration, data)
        else:
            info = self._jira(issue, integration, data)
        if ExternalIssue.objects.filter(issue=issue, provider=data["provider"], key=info["key"]).exists():
            raise Conflict(f"{info['key']} ya está enlazado a este issue.")
        link = ExternalIssue(
            issue=issue, integration=integration, provider=data["provider"], key=info["key"], created_by=request.user
        )
        link.external_id = info["externalId"]
        link.repo = info.get("repo") or ""
        apply_info(link, info)
        link.save()
        return Response(external_dict(link), status=status.HTTP_201_CREATED)

    def _github(self, project_obj, issue, integration, data) -> dict:
        client = github_client(integration)
        repo = None
        if data.get("repositoryId"):
            repo = _org_repo(project_obj.organization, data["repositoryId"])
        if data["action"] == "create":
            if repo is None:
                raise bad_request("Elige un repositorio.")
            if not data.get("title"):
                raise bad_request("El título es obligatorio.")
            body = data.get("body")
            if body is None:
                body = build_prefill(issue, Provider.GITHUB)["body"]
            assignees = [data["assignee"]] if data.get("assignee") else []
            return call(
                integration, client.create_issue, repo.full_name, data["title"], body, data["labels"], assignees
            )
        try:
            full_name, number = clients.parse_github_reference(
                data.get("reference", ""), repo.full_name if repo else None
            )
        except ProviderError as exc:
            raise api_error(exc) from None
        return call(integration, client.get_issue, full_name, number)

    def _jira(self, issue, integration, data) -> dict:
        client = jira_client(integration)
        if data["action"] == "create":
            if not data.get("projectKey") or not data.get("issueTypeId"):
                raise bad_request("Elige el proyecto y el tipo de issue de Jira.")
            if not data.get("title"):
                raise bad_request("El título es obligatorio.")
            body = data.get("body")
            if body is None:
                body = build_prefill(issue, Provider.JIRA)["body"]
            return call(
                integration,
                client.create_issue,
                data["projectKey"].upper(),
                data["issueTypeId"],
                data["title"],
                body,
                data["labels"],
            )
        try:
            key = clients.parse_jira_reference(data.get("reference", ""))
        except ProviderError as exc:
            raise api_error(exc) from None
        return call(integration, client.get_issue, key)


class ExternalIssuePrefillView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        provider = request.query_params.get("provider") or Provider.GITHUB
        if provider not in Provider.values:
            raise bad_request("Proveedor inválido.")
        return Response(build_prefill(_issue(project_obj, issue_id), provider))


class ExternalIssueDetailView(APIView):
    def delete(self, request, org, project, issue_id, link_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _issue(project_obj, issue_id)
        link = issue.external_issues.filter(pk=link_id).first()
        if link is None:
            raise exceptions.NotFound("Enlace no encontrado.")
        link.delete()
        return no_content()
