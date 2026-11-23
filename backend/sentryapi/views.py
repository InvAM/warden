"""Sentry API v0 subset used by `sentry-cli` 2.x/3.x and the Sentry bundler plugins.

Authentication: `Authorization: Bearer <token>` (personal token or organization auth token). Errors keep Warden's
`{"detail": "..."}` shape, which is also Sentry's.
"""

import io
import logging
import re
import zipfile

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from rest_framework import exceptions, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apitokens.authentication import BearerTokenAuthentication
from issues.models import Event, Issue, IssueStatus
from issues.workflow import set_status
from orgs.models import Organization, Project, Role
from releases.models import Deploy, Release, ReleaseCommit, ReleaseProject, ReleaseStatus, is_valid_version
from releases.services import (
    forget_known_releases,
    get_or_create_release,
    link_projects,
    parse_datetime,
    set_commits,
    set_refs,
)
from releases.stats import release_stats
from symbols import services as files
from symbols.models import ArtifactBundle, DebugFile, ReleaseFile, StoredFile
from warden.api import no_content

from . import serializers as ser
from .access import HasToken, accessible_orgs, find_project, get_org, get_project, token_projects

logger = logging.getLogger("warden.sentryapi")

DEFAULT_PER_PAGE = 100
MAX_PER_PAGE = 1000
ACCEPT = [
    "debug_files",
    "release_files",
    "pdbs",
    "portablepdbs",
    "sources",
    "bcsymbolmaps",
    "il2cpp",
    "artifact_bundles",
    "artifact_bundles_v2",
    "proguard",
]


class V0View(APIView):
    authentication_classes = [BearerTokenAuthentication]
    permission_classes = [HasToken]
    parser_classes = [JSONParser, MultiPartParser, FormParser]


# --- pagination (Sentry cursor + Link header) -------------------------------------------------


def paginate(request, items, default: int = DEFAULT_PER_PAGE):
    """Slice `items` (queryset or list) with Sentry-style cursors `0:<offset>:0`; returns (page, headers)."""
    try:
        per_page = min(max(int(request.query_params.get("per_page", default)), 1), MAX_PER_PAGE)
    except ValueError:
        per_page = default
    cursor = request.query_params.get("cursor") or ""
    match = re.fullmatch(r"\d+:(\d+):\d", cursor)
    offset = int(match.group(1)) if match else 0
    page = list(items[offset : offset + per_page + 1])
    has_next = len(page) > per_page
    page = page[:per_page]
    base = request.build_absolute_uri(request.path)
    prev_cursor = f"0:{max(offset - per_page, 0)}:1"
    next_cursor = f"0:{offset + per_page}:0"
    link = (
        f'<{base}?cursor={prev_cursor}>; rel="previous"; results="{"true" if offset else "false"}"; '
        f'cursor="{prev_cursor}", '
        f'<{base}?cursor={next_cursor}>; rel="next"; results="{"true" if has_next else "false"}"; '
        f'cursor="{next_cursor}"'
    )
    return page, {"Link": link}


def _error(message: str, code: int = 400) -> Response:
    return Response({"detail": message}, status=code)


# --- auth / organizations / projects ----------------------------------------------------------


class IndexView(V0View):
    def get(self, request):
        auth = request.auth
        user = None
        if auth.kind == "user":
            user = {
                "id": str(request.user.pk),
                "email": request.user.email,
                "name": request.user.display_name,
                "username": request.user.email,
            }
        return Response({"version": "0", "auth": {"scopes": list(auth.scopes)}, "user": user})


class OrganizationListView(V0View):
    def get(self, request):
        page, headers = paginate(request, accessible_orgs(request))
        return Response([ser.organization_v0(o) for o in page], headers=headers)


class OrganizationDetailView(V0View):
    def get(self, request, org):
        return Response(ser.organization_v0(get_org(request, org, "org:read")))


class OrganizationProjectsView(V0View):
    def get(self, request, org):
        organization = get_org(request, org, "project:read")
        projects = token_projects(organization).select_related("organization").order_by("slug")
        page, headers = paginate(request, projects)
        return Response([ser.project_v0(p) for p in page], headers=headers)


class ProjectDetailView(V0View):
    def get(self, request, org, project):
        return Response(ser.project_v0(get_project(request, org, project, "project:read")))


class OrganizationReposView(V0View):
    """Warden has no VCS integrations: no repositories are "connected", so sentry-cli `set-commits` (also with
    `--auto` or `--commit`) falls back to sending the commits it reads from the local git checkout."""

    def get(self, request, org):
        get_org(request, org, "org:read")
        return Response([], headers={"Link": ""})


# --- releases ---------------------------------------------------------------------------------


def _projects_from_payload(organization: Organization, values) -> list[Project]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise exceptions.ValidationError({"detail": ["`projects` debe ser una lista."]})
    found, missing = [], []
    for value in values:
        project = find_project(organization, value)
        (found if project else missing).append(project or value)
    if missing:
        raise exceptions.ValidationError({"detail": [f"Proyectos inválidos: {', '.join(map(str, missing))}"]})
    return found


def _get_release(organization: Organization, version: str, project: Project | None = None) -> Release:
    qs = Release.objects.filter(organization=organization, version=version)
    if project is not None:
        qs = qs.filter(release_projects__project=project)
    elif getattr(organization, "_token_restricted", False):
        qs = qs.filter(release_projects__project__in=token_projects(organization)).distinct()
    release = qs.first()
    if release is None:
        raise exceptions.NotFound("Release no encontrado.")
    release.organization = organization  # keeps the token's project visibility for later lookups
    return release


def _release_response(release: Release, status_code: int = 200, project_ids=None) -> Response:
    projects = list(
        Project.objects.filter(pk__in=ReleaseProject.objects.filter(release=release).values("project_id")).order_by(
            "slug"
        )
    )
    stats = release_stats([release], project_ids)[release.pk]
    return Response(ser.release_v0(release, stats, projects), status=status_code)


def _apply_release_fields(release: Release, data: dict) -> None:
    changed = []
    for key, field in (("ref", "ref"), ("url", "url")):
        if key in data and data[key] is not None:
            setattr(release, field, str(data[key])[: 250 if key == "ref" else 500])
            changed.append(field)
    for key, field in (("dateReleased", "date_released"), ("dateStarted", "date_started")):
        if key in data:
            value = parse_datetime(data[key]) if data[key] else None
            setattr(release, field, value)
            changed.append(field)
    if data.get("status") in (ReleaseStatus.OPEN, ReleaseStatus.ARCHIVED):
        release.status = data["status"]
        changed.append("status")
    if changed:
        release.save(update_fields=changed)
    if isinstance(data.get("commits"), list):
        set_commits(release, data["commits"])
    if isinstance(data.get("refs"), list):
        set_refs(release, data["refs"])


def _create_release(request, organization: Organization, data: dict, extra_projects=()) -> Response:
    version = data.get("version")
    if not isinstance(version, str) or not is_valid_version(version):
        return _error("Versión de release inválida (no puede estar vacía ni contener `/`, saltos de línea o tabs).")
    projects = _projects_from_payload(organization, data.get("projects")) + list(extra_projects)
    if not projects:
        existing = Release.objects.filter(organization=organization, version=version).first()
        if existing is None:
            return _error("Indica al menos un proyecto para el release.")
        # sentry-cli's legacy uploads "ensure" the release exists without naming projects.
        return _release_response(existing, status.HTTP_208_ALREADY_REPORTED)
    created_by = request.user if request.auth.kind == "user" else None
    with transaction.atomic():
        release, created = get_or_create_release(
            organization,
            version,
            projects,
            created_by=created_by,
            ref=str(data.get("ref") or "")[:250] or None,
            url=str(data.get("url") or "")[:500] or None,
            date_started=parse_datetime(data.get("dateStarted")),
            date_released=parse_datetime(data.get("dateReleased")),
        )
        if not created:
            _apply_release_fields(release, {k: v for k, v in data.items() if k in ("ref", "url", "dateReleased")})
        if isinstance(data.get("commits"), list):
            set_commits(release, data["commits"])
        if isinstance(data.get("refs"), list):
            set_refs(release, data["refs"])
    return _release_response(release, status.HTTP_201_CREATED if created else status.HTTP_208_ALREADY_REPORTED)


def _list_releases(request, organization: Organization, project: Project | None) -> Response:
    releases = Release.objects.filter(organization=organization)
    project_filter = request.query_params.getlist("project")
    if project is not None:
        releases = releases.filter(release_projects__project=project)
    elif project_filter:
        ids = [find_project(organization, p) for p in project_filter]
        releases = releases.filter(release_projects__project__in=[p for p in ids if p]).distinct()
    elif getattr(organization, "_token_restricted", False):
        releases = releases.filter(release_projects__project__in=token_projects(organization)).distinct()
    query = request.query_params.get("query")
    if query:
        releases = releases.filter(version__icontains=query)
    page, headers = paginate(request, releases.order_by("-date_created", "-id"))
    stats = release_stats(page, [project.pk] if project else None)
    project_map: dict[int, list[Project]] = {}
    for rp in ReleaseProject.objects.filter(release__in=page).select_related("project"):
        project_map.setdefault(rp.release_id, []).append(rp.project)
    data = [ser.release_v0(r, stats[r.pk], project_map.get(r.pk, [])) for r in page]
    return Response(data, headers=headers)


class OrganizationReleasesView(V0View):
    def get(self, request, org):
        return _list_releases(request, get_org(request, org, "project:releases"), None)

    def post(self, request, org):
        return _create_release(request, get_org(request, org, "project:releases"), request.data)


class ProjectReleasesView(V0View):
    def get(self, request, org, project):
        project_obj = get_project(request, org, project, "project:releases")
        return _list_releases(request, project_obj.organization, project_obj)

    def post(self, request, org, project):
        project_obj = get_project(request, org, project, "project:releases")
        return _create_release(request, project_obj.organization, request.data, [project_obj])


class ReleaseDetailView(V0View):
    def _resolve(self, request, org, version, project=None, min_role=Role.MEMBER):
        if project is not None:
            project_obj = get_project(request, org, project, "project:releases", min_role)
            return _get_release(project_obj.organization, version, project_obj), project_obj
        organization = get_org(request, org, "project:releases", min_role)
        return _get_release(organization, version), None

    def get(self, request, org, version, project=None):
        release, project_obj = self._resolve(request, org, version, project)
        return _release_response(release, project_ids=[project_obj.pk] if project_obj else None)

    def put(self, request, org, version, project=None):
        release, _ = self._resolve(request, org, version, project)
        data = request.data if isinstance(request.data, dict) else {}
        with transaction.atomic():
            if isinstance(data.get("projects"), list):
                link_projects(release, _projects_from_payload(release.organization, data["projects"]))
            _apply_release_fields(release, data)
        release.refresh_from_db()
        return _release_response(release)

    def delete(self, request, org, version, project=None):
        min_role = Role.ADMIN if request.auth.kind == "user" else Role.MEMBER
        release, _ = self._resolve(request, org, version, project, min_role)
        release.delete()
        forget_known_releases()  # events may create it again
        return no_content()


class ReleaseCommitsView(V0View):
    def get(self, request, org, version, project=None):
        organization = get_org(request, org, "project:releases")
        release = _get_release(organization, version)
        commits = (
            ReleaseCommit.objects.filter(release=release)
            .select_related("commit", "commit__repository")
            .order_by("order", "id")
        )
        page, headers = paginate(request, commits)
        return Response([ser.commit_v0(rc.commit) for rc in page], headers=headers)


class PreviousReleaseWithCommitsView(V0View):
    def get(self, request, org, version):
        organization = get_org(request, org, "project:releases")
        current = Release.objects.filter(organization=organization, version=version).first()
        qs = Release.objects.filter(organization=organization, release_commits__isnull=False).distinct()
        if current is not None:
            qs = qs.exclude(pk=current.pk).filter(
                Q(date_created__lt=current.date_created) | Q(date_created=current.date_created, pk__lt=current.pk)
            )
            project_ids = list(current.release_projects.values_list("project_id", flat=True))
            if project_ids:
                qs = qs.filter(release_projects__project_id__in=project_ids)
        previous = qs.order_by("-date_created", "-id").first()
        if previous is None:
            return Response({})
        return _release_response(previous)


class ReleaseDeploysView(V0View):
    def get(self, request, org, version):
        release = _get_release(get_org(request, org, "project:releases"), version)
        page, headers = paginate(request, Deploy.objects.filter(release=release).order_by("-date_finished", "-id"))
        return Response([ser.deploy_v0(d) for d in page], headers=headers)

    def post(self, request, org, version):
        organization = get_org(request, org, "project:releases")
        release = _get_release(organization, version)
        data = request.data if isinstance(request.data, dict) else {}
        environment = str(data.get("environment") or "").strip()
        if not environment or len(environment) > 64 or "/" in environment:
            return _error("`environment` es obligatorio (máx. 64 caracteres, sin `/`).")
        if isinstance(data.get("projects"), list):
            link_projects(release, _projects_from_payload(organization, data["projects"]))
        deploy = Deploy.objects.create(
            release=release,
            environment=environment,
            name=str(data.get("name") or "")[:200],
            url=str(data.get("url") or "")[:500],
            date_started=parse_datetime(data.get("dateStarted")),
            date_finished=parse_datetime(data.get("dateFinished")) or timezone.now(),
        )
        return Response(ser.deploy_v0(deploy), status=status.HTTP_201_CREATED)


# --- chunk upload + assemble ------------------------------------------------------------------


class ChunkUploadView(V0View):
    def get(self, request, org):
        get_org(request, org, "project:releases")
        return Response(
            {
                # Relative: sentry-cli joins it with its configured URL (works behind any proxy/host name).
                "url": f"/api/0/organizations/{org}/chunk-upload/",
                "chunkSize": files.CHUNK_SIZE,
                "chunksPerRequest": files.CHUNKS_PER_REQUEST,
                "maxFileSize": files.MAX_FILE_SIZE,
                "maxRequestSize": files.MAX_REQUEST_SIZE,
                "concurrency": 4,
                "hashAlgorithm": "sha1",
                "compression": ["gzip"],
                "accept": ACCEPT,
                "maxWait": 60,
            }
        )

    def post(self, request, org):
        organization = get_org(request, org, "project:releases")
        stored = 0
        for field, compressed in (("file", False), ("file_gzip", True)):
            for upload in request.FILES.getlist(field):
                expected = (upload.name or "").strip().lower()
                try:
                    files.store_chunk(
                        organization, upload.read(), expected if files.is_sha1(expected) else None, compressed
                    )
                except files.AssembleError as exc:
                    return _error(str(exc))
                stored += 1
        if not stored:
            return _error("No se recibieron chunks (campos `file` / `file_gzip`).")
        return Response(status=status.HTTP_200_OK)


def _assemble_request(data) -> tuple[str, list[str]]:
    if not isinstance(data, dict):
        raise exceptions.ValidationError({"detail": ["Cuerpo JSON inválido."]})
    checksum = str(data.get("checksum") or "").lower()
    chunks = [str(c).lower() for c in data.get("chunks") or [] if isinstance(c, str)]
    if not files.is_sha1(checksum) or not all(files.is_sha1(c) for c in chunks):
        raise exceptions.ValidationError({"detail": ["`checksum` y `chunks` deben ser sha1 en hexadecimal."]})
    return checksum, chunks


def _assemble_state(state: str, missing=(), detail: str | None = None, **extra) -> dict:
    body = {"state": state, "missingChunks": list(missing), "detail": detail}
    body.update(extra)
    return body


class ArtifactBundleAssembleView(V0View):
    def post(self, request, org):
        organization = get_org(request, org, "project:releases")
        checksum, chunks = _assemble_request(request.data)
        projects = _projects_from_payload(organization, request.data.get("projects"))
        if not projects:
            return _error("Indica al menos un proyecto (`projects`).")
        version = str(request.data.get("version") or "")[:250]
        dist = str(request.data.get("dist") or "")[:64]
        existing = ArtifactBundle.objects.filter(organization=organization, checksum=checksum).first()
        if existing is not None:
            files.create_artifact_bundle(organization, checksum, b"", projects, version, dist)
            return Response(_assemble_state("ok"))
        missing = files.missing_chunks(organization, chunks)
        if missing:
            return Response(_assemble_state("not_found", missing))
        try:
            data = files.assemble_bytes(organization, checksum, chunks)
            files.create_artifact_bundle(organization, checksum, data, projects, version, dist)
        except files.AssembleError as exc:
            return Response(_assemble_state("error", detail=str(exc)))
        files.release_chunks(organization, chunks)
        return Response(_assemble_state("ok"))


class ReleaseAssembleView(V0View):
    """Legacy release bundles (sentry-cli without artifact bundle support / `files upload`)."""

    def post(self, request, org, version):
        organization = get_org(request, org, "project:releases")
        release = _get_release(organization, version)
        checksum, chunks = _assemble_request(request.data)
        missing = files.missing_chunks(organization, chunks)
        if missing:
            return Response(_assemble_state("not_found", missing))
        try:
            data = files.assemble_bytes(organization, checksum, chunks)
            files.create_release_files_from_bundle(organization, release.version, data)
        except files.AssembleError as exc:
            return Response(_assemble_state("error", detail=str(exc)))
        files.release_chunks(organization, chunks)
        return Response(_assemble_state("ok"))


# --- legacy release files ---------------------------------------------------------------------


def _release_for_files(request, org, version, project=None, min_role=Role.MEMBER) -> Release:
    if project is not None:
        project_obj = get_project(request, org, project, "project:releases", min_role)
        return _get_release(project_obj.organization, version, project_obj)
    return _get_release(get_org(request, org, "project:releases", min_role), version)


class ReleaseFilesView(V0View):
    def get(self, request, org, version, project=None):
        release = _release_for_files(request, org, version, project)
        qs = ReleaseFile.objects.filter(organization=release.organization, release=release.version).select_related(
            "file"
        )
        checksums = request.query_params.getlist("checksum")
        if checksums:
            qs = qs.filter(file__checksum__in=checksums)
        query = request.query_params.get("query")
        if query:
            qs = qs.filter(name__icontains=query)
        page, headers = paginate(request, qs.order_by("name", "id"))
        return Response([ser.release_file_v0(f) for f in page], headers=headers)

    def post(self, request, org, version, project=None):
        release = _release_for_files(request, org, version, project)
        upload = request.FILES.get("file")
        if upload is None:
            return _error("Falta el archivo (`file`).")
        name = str(request.data.get("name") or upload.name or "").strip()
        if not name:
            return _error("Falta el nombre (`name`).")
        dist = str(request.data.get("dist") or "")[:64]
        headers = {}
        for raw in request.data.getlist("header") if hasattr(request.data, "getlist") else []:
            key, sep, value = str(raw).partition(":")
            if sep and key.strip():
                headers[key.strip()] = value.strip()
        if ReleaseFile.objects.filter(
            organization=release.organization, release=release.version, dist=dist, name=name[:500]
        ).exists():
            return _error("Ya existe un archivo con ese nombre en el release.", status.HTTP_409_CONFLICT)
        data = upload.read()
        if len(data) > 40 * 1024 * 1024:
            return _error("El archivo supera el tamaño máximo (40 MB).", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        release_file, _ = files.save_release_file(release.organization, release.version, dist, name, data, headers)
        return Response(ser.release_file_v0(release_file), status=status.HTTP_201_CREATED)


class ReleaseFileDetailView(V0View):
    def _file(self, request, org, version, file_id, project=None, min_role=Role.MEMBER) -> ReleaseFile:
        release = _release_for_files(request, org, version, project, min_role)
        release_file = (
            ReleaseFile.objects.filter(organization=release.organization, release=release.version, pk=file_id)
            .select_related("file")
            .first()
        )
        if release_file is None:
            raise exceptions.NotFound("Archivo no encontrado.")
        return release_file

    def get(self, request, org, version, file_id, project=None):
        release_file = self._file(request, org, version, file_id, project)
        if request.query_params.get("download"):
            response = HttpResponse(files.read_file(release_file.file), content_type="application/octet-stream")
            response["Content-Disposition"] = f'attachment; filename="{release_file.name.rsplit("/", 1)[-1]}"'
            return response
        return Response(ser.release_file_v0(release_file))

    def delete(self, request, org, version, file_id, project=None):
        self._file(request, org, version, file_id, project).delete()
        return no_content()


# --- debug information files ------------------------------------------------------------------


def _dif_for(project: Project, checksum: str) -> DebugFile | None:
    stored = StoredFile.objects.filter(organization_id=project.organization_id, checksum=checksum).first()
    if stored is None:
        return None
    return DebugFile.objects.filter(project=project, file=stored).select_related("file").first()


class DifAssembleView(V0View):
    def post(self, request, org, project):
        project_obj = get_project(request, org, project, "project:releases")
        if not isinstance(request.data, dict):
            return _error("Cuerpo JSON inválido.")
        response = {}
        for checksum, spec in request.data.items():
            checksum = str(checksum).lower()
            if not files.is_sha1(checksum) or not isinstance(spec, dict):
                continue
            chunks = [str(c).lower() for c in spec.get("chunks") or [] if isinstance(c, str)]
            name = str(spec.get("name") or "")[:500]
            debug_id = spec.get("debug_id")
            existing = _dif_for(project_obj, checksum)
            if existing is not None:
                response[checksum] = _assemble_state("ok", dif=ser.dif_v0(existing))
                continue
            stored = files.stored_file(project_obj.organization, checksum)
            try:
                if stored is not None:
                    data = files.read_file(stored)
                else:
                    missing = files.missing_chunks(project_obj.organization, chunks)
                    if missing or not chunks:
                        response[checksum] = _assemble_state("not_found", missing or [])
                        continue
                    data = files.assemble_bytes(project_obj.organization, checksum, chunks)
                debug_file = files.create_debug_file(
                    project_obj,
                    data,
                    name,
                    debug_id=str(debug_id) if debug_id else None,
                    uploaded_by=request.user if request.auth.kind == "user" else None,
                )
            except files.AssembleError as exc:
                response[checksum] = _assemble_state("error", detail=str(exc))
                continue
            files.release_chunks(project_obj.organization, chunks)
            response[checksum] = _assemble_state("ok", dif=ser.dif_v0(debug_file))
        return Response(response)


class DsymsView(V0View):
    def get(self, request, org, project):
        project_obj = get_project(request, org, project, "project:read")
        qs = DebugFile.objects.filter(project=project_obj).select_related("file")
        query = request.query_params.get("query") or request.query_params.get("debug_id")
        if query:
            qs = qs.filter(Q(debug_id__icontains=query.lower()) | Q(object_name__icontains=query))
        page, headers = paginate(request, qs.order_by("-created_at", "-id"))
        return Response([ser.dif_v0(d) for d in page], headers=headers)

    def post(self, request, org, project):
        """Legacy upload: a single DIF or a zip of DIFs in the `file` field."""
        project_obj = get_project(request, org, project, "project:releases")
        upload = request.FILES.get("file")
        if upload is None:
            return _error("Falta el archivo (`file`).")
        data = upload.read()
        entries: list[tuple[str, bytes]] = []
        if data[:4] == b"PK\x03\x04":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for info in archive.infolist():
                        if not info.is_dir() and info.file_size:
                            entries.append((info.filename, archive.read(info)))
            except zipfile.BadZipFile:
                return _error("Zip inválido.")
        else:
            entries.append((upload.name or "debug-file", data))
        created = []
        for name, content in entries:
            try:
                created.append(files.create_debug_file(project_obj, content, name))
            except files.AssembleError as exc:
                logger.info("skipping %s: %s", name, exc)
        return Response([ser.dif_v0(d) for d in created], status=status.HTTP_201_CREATED)

    def delete(self, request, org, project):
        project_obj = get_project(request, org, project, "project:write", Role.ADMIN)
        ids = request.query_params.getlist("id")
        deleted, _ = DebugFile.objects.filter(project=project_obj, pk__in=[i for i in ids if i.isdigit()]).delete()
        if not deleted:
            raise exceptions.NotFound("Archivo de depuración no encontrado.")
        return no_content()


class DsymsUnknownView(V0View):
    def get(self, request, org, project):
        project_obj = get_project(request, org, project, "project:read")
        checksums = [c.lower() for c in request.query_params.getlist("checksums") if files.is_sha1(c.lower())]
        known = set(
            DebugFile.objects.filter(project=project_obj, file__checksum__in=checksums).values_list(
                "file__checksum", flat=True
            )
        )
        return Response({"missing": [c for c in checksums if c not in known]})


class ProguardArtifactReleasesView(V0View):
    """`upload-proguard --version` (2.x) associates a mapping UUID with a release."""

    def post(self, request, org, project):
        project_obj = get_project(request, org, project, "project:releases")
        data = request.data if isinstance(request.data, dict) else {}
        mapping_uuid = files.normalize_dif_id(str(data.get("proguard_uuid") or ""))
        release_name = str(data.get("release_name") or "")
        debug_file = DebugFile.objects.filter(project=project_obj, debug_id=mapping_uuid, kind="proguard").first()
        if debug_file is None or not release_name:
            raise exceptions.NotFound("Mapping de ProGuard no encontrado.")
        releases = set(debug_file.data.get("releases") or [])
        if release_name in releases:
            return _error("La asociación ya existe.", status.HTTP_409_CONFLICT)
        debug_file.data = {**debug_file.data, "releases": sorted(releases | {release_name})}
        debug_file.save(update_fields=["data"])
        return Response(status=status.HTTP_201_CREATED)


# --- issues / events (sentry-cli `issues` and `events` commands) ------------------------------

_STATUS_ALIASES = {
    "unresolved": IssueStatus.UNRESOLVED,
    "resolved": IssueStatus.RESOLVED,
    "ignored": IssueStatus.IGNORED,
    "muted": IssueStatus.IGNORED,
    "resolvedInNextRelease": IssueStatus.RESOLVED,
}


def _issue_queryset(request, project: Project):
    qs = Issue.objects.filter(project=project).select_related("project__organization")
    ids = [i for i in request.query_params.getlist("id") if i.isdigit()]
    if ids:
        qs = qs.filter(pk__in=ids)
    status_param = request.query_params.get("status")
    query = request.query_params.get("query", "is:unresolved" if not ids and not status_param else "")
    match = re.search(r"\bis:(\w+)", query or "")
    wanted = status_param or (match.group(1) if match else None)
    if wanted in _STATUS_ALIASES:
        qs = qs.filter(status=_STATUS_ALIASES[wanted])
    text = re.sub(r"\bis:\w+", "", query or "").strip()
    if text:
        qs = qs.filter(Q(title__icontains=text) | Q(culprit__icontains=text))
    return qs.order_by("-last_seen", "-id")


class ProjectIssuesView(V0View):
    def get(self, request, org, project):
        project_obj = get_project(request, org, project, "event:read")
        page, headers = paginate(request, _issue_queryset(request, project_obj), default=25)
        return Response([ser.issue_v0(i, project_obj) for i in page], headers=headers)

    def put(self, request, org, project):
        project_obj = get_project(request, org, project, "event:write")
        data = request.data if isinstance(request.data, dict) else {}
        new_status = _STATUS_ALIASES.get(str(data.get("status")))
        if new_status is None:
            return _error("`status` inválido (unresolved, resolved, ignored).")
        user = request.user if getattr(request.user, "pk", None) else None
        ids = list(_issue_queryset(request, project_obj).values_list("pk", flat=True)[:1000])
        set_status(Issue.objects.filter(pk__in=ids), new_status, user)
        return Response({"status": new_status, "updated": len(ids)})


class ProjectEventsView(V0View):
    def get(self, request, org, project):
        project_obj = get_project(request, org, project, "event:read")
        events = Event.objects.filter(project=project_obj).order_by("-timestamp", "-id")
        page, headers = paginate(request, events, default=100)
        return Response(
            [
                {
                    "id": e.event_id,
                    "eventID": e.event_id,
                    "groupID": str(e.issue_id),
                    "dateCreated": e.timestamp.isoformat(),
                    "title": e.title,
                    "message": e.message,
                    "platform": e.platform,
                    "projectID": str(project_obj.pk),
                    "user": (e.data or {}).get("user"),
                    "tags": [{"key": k, "value": v} for k, v in e.tags or []],
                }
                for e in page
            ],
            headers=headers,
        )


# --- fallbacks --------------------------------------------------------------------------------

# Known Sentry endpoints Warden deliberately does not implement (answer 501 so tools fail clearly). Region
# lookups (`users/me/regions`, `organizations/{org}/region`) get a 404, which sentry-cli reads as "self-hosted".
_UNSUPPORTED = re.compile(
    r"^(organizations/[^/]+/(monitors|code-mappings|preprodartifacts|events|integrations)|"
    r"projects/[^/]+/[^/]+/(files/preprodartifacts|preprodartifacts|user-feedback)|"
    r"organizations/[^/]+/releases/[^/]+/(health|sessions))"
)


@csrf_exempt
def not_supported(request, path: str = ""):
    path = path.strip("/")
    if _UNSUPPORTED.match(path):
        return JsonResponse(
            {"detail": f"Warden no implementa este endpoint de la API de Sentry: /api/0/{path}/"}, status=501
        )
    return JsonResponse(
        {
            "detail": f"Endpoint desconocido de la API compatible con Sentry: /api/0/{path}/. "
            "Consulta docs/features/releases.md para ver los endpoints soportados."
        },
        status=404,
    )
