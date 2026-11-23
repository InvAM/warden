"""Chunk upload, file assembly and indexing of artifact bundles, release files and debug files."""

import gzip
import hashlib
import io
import json
import logging
import re
import zipfile
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from orgs.models import Organization, Project

from . import storage
from .difs import DifInfo, detect_dif
from .models import ArtifactBundle, ArtifactBundleEntry, DebugFile, FileChunk, ReleaseFile, StoredFile

logger = logging.getLogger("warden.symbols")

CHUNK_SIZE = 8 * 1024 * 1024
CHUNKS_PER_REQUEST = 64
MAX_REQUEST_SIZE = 16 * 1024 * 1024  # fits under the QA nginx `client_max_body_size 20m`
MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024
MAX_BUNDLE_FILES = 20000
CHUNK_TTL = timedelta(hours=24)

_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")


class AssembleError(Exception):
    pass


def is_sha1(value) -> bool:
    return isinstance(value, str) and bool(_SHA1_RE.match(value))


def sha1_hex(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


# --- chunks -----------------------------------------------------------------------------------


def store_chunk(organization: Organization, data: bytes, expected: str | None = None, compressed: bool = False) -> str:
    if compressed:
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as exc:
            raise AssembleError("Chunk gzip inválido.") from exc
    if len(data) > CHUNK_SIZE:
        raise AssembleError("El chunk supera el tamaño máximo.")
    checksum = sha1_hex(data)
    if expected and expected.lower() != checksum:
        raise AssembleError(f"El checksum del chunk no coincide ({expected}).")
    storage.save_bytes(storage.chunk_key(organization.pk, checksum), data)
    try:
        with transaction.atomic():
            FileChunk.objects.get_or_create(organization=organization, checksum=checksum, defaults={"size": len(data)})
    except IntegrityError:
        pass
    return checksum


def missing_chunks(organization: Organization, chunks: list[str]) -> list[str]:
    present = set(
        FileChunk.objects.filter(organization=organization, checksum__in=chunks).values_list("checksum", flat=True)
    )
    out, seen = [], set()
    for checksum in chunks:
        if checksum not in present and checksum not in seen:
            out.append(checksum)
            seen.add(checksum)
    return out


def stored_file(organization: Organization, checksum: str) -> StoredFile | None:
    return StoredFile.objects.filter(organization=organization, checksum=checksum).first()


def store_file(organization: Organization, data: bytes) -> StoredFile:
    checksum = sha1_hex(data)
    existing = stored_file(organization, checksum)
    if existing is not None and storage.files_storage().exists(existing.key):
        return existing
    key = storage.save_bytes(storage.file_key(organization.pk, checksum), data)
    try:
        with transaction.atomic():
            obj, _ = StoredFile.objects.update_or_create(
                organization=organization, checksum=checksum, defaults={"size": len(data), "key": key}
            )
    except IntegrityError:
        obj = StoredFile.objects.get(organization=organization, checksum=checksum)
    return obj


def assemble_bytes(organization: Organization, checksum: str, chunks: list[str]) -> bytes:
    """Concatenate uploaded chunks and verify the whole-file sha1."""
    buf = io.BytesIO()
    for chunk in chunks:
        try:
            buf.write(storage.read_bytes(storage.chunk_key(organization.pk, chunk)))
        except (FileNotFoundError, OSError) as exc:
            raise AssembleError(f"Falta el chunk {chunk}.") from exc
        if buf.tell() > MAX_FILE_SIZE:
            raise AssembleError("El archivo supera el tamaño máximo.")
    data = buf.getvalue()
    if sha1_hex(data) != checksum:
        raise AssembleError("El checksum del archivo ensamblado no coincide.")
    return data


def release_chunks(organization: Organization, chunks: list[str]) -> None:
    """Assembled chunks are not needed anymore (the file is stored whole)."""
    for checksum in set(chunks):
        storage.delete_key(storage.chunk_key(organization.pk, checksum))
    FileChunk.objects.filter(organization=organization, checksum__in=list(set(chunks))).delete()


def read_file(stored: StoredFile) -> bytes:
    return storage.read_bytes(stored.key)


# --- artifact bundles and release bundles -----------------------------------------------------


@dataclass
class BundleFile:
    path: str
    url: str
    file_type: str
    headers: dict
    data: bytes


@dataclass
class ParsedBundle:
    manifest: dict
    files: list[BundleFile] = field(default_factory=list)


def _header(headers: dict, name: str) -> str | None:
    for key, value in (headers or {}).items():
        if key.lower() == name:
            return str(value)
    return None


def normalize_debug_id(value) -> str:
    """Lowercase UUID form (`xxxxxxxx-xxxx-...`), dropping an optional age/appendix."""
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    hexes = text.replace("-", "")
    if re.fullmatch(r"[0-9a-f]{32}([0-9a-f]{1,8})?", hexes):
        h = hexes[:32]
        return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    return text[:40]


def parse_bundle(data: bytes) -> ParsedBundle:
    """Read a sentry-cli source bundle (`SYSB` header + zip with `manifest.json`)."""
    if data[:4] == b"SYSB":
        data = data[8:]
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AssembleError("El bundle no es un archivo zip válido.") from exc
    with archive:
        try:
            manifest = json.loads(archive.read("manifest.json"))
        except (KeyError, ValueError) as exc:
            raise AssembleError("El bundle no tiene un manifest.json válido.") from exc
        files_meta = manifest.get("files") or {}
        if not isinstance(files_meta, dict):
            raise AssembleError("manifest.json inválido.")
        if len(files_meta) > MAX_BUNDLE_FILES:
            raise AssembleError("El bundle tiene demasiados archivos.")
        parsed = ParsedBundle(manifest)
        for path, meta in files_meta.items():
            meta = meta if isinstance(meta, dict) else {}
            try:
                content = archive.read(path)
            except KeyError:
                continue
            headers = meta.get("headers") if isinstance(meta.get("headers"), dict) else {}
            parsed.files.append(
                BundleFile(
                    path=str(path)[:500],
                    url=str(meta.get("url") or "")[:500],
                    file_type=str(meta.get("type") or "")[:32],
                    headers={str(k)[:100]: str(v)[:1000] for k, v in headers.items()},
                    data=content,
                )
            )
    return parsed


@transaction.atomic
def create_artifact_bundle(
    organization: Organization,
    checksum: str,
    data: bytes,
    projects: list[Project],
    release: str = "",
    dist: str = "",
) -> ArtifactBundle:
    existing = ArtifactBundle.objects.filter(organization=organization, checksum=checksum).first()
    if existing is not None:
        existing.projects.add(*projects)
        if release and not existing.release:
            existing.release, existing.dist = release, dist or ""
            existing.save(update_fields=["release", "dist"])
        return existing
    parsed = parse_bundle(data)
    manifest = parsed.manifest
    bundle = ArtifactBundle.objects.create(
        organization=organization,
        bundle_id=str(manifest.get("debug_id") or manifest.get("bundle_id") or "")[:64],
        checksum=checksum,
        size=len(data),
        release=(release or str(manifest.get("release") or ""))[:250],
        dist=(dist or str(manifest.get("dist") or ""))[:64],
        artifact_count=len(parsed.files),
    )
    bundle.projects.add(*projects)
    entries = []
    for item in parsed.files:
        stored = store_file(organization, item.data)
        debug_id = normalize_debug_id(_header(item.headers, "debug-id") or _header(item.headers, "debug_id") or "")
        entries.append(
            ArtifactBundleEntry(
                bundle=bundle,
                path=item.path,
                file=stored,
                url=item.url,
                debug_id=debug_id,
                file_type=item.file_type,
                headers=item.headers,
            )
        )
    ArtifactBundleEntry.objects.bulk_create(entries)
    return bundle


@transaction.atomic
def create_release_files_from_bundle(organization: Organization, release: str, data: bytes) -> int:
    """Legacy release bundle (`releases/{version}/assemble/`): one `ReleaseFile` per bundled file."""
    parsed = parse_bundle(data)
    dist = str(parsed.manifest.get("dist") or "")[:64]
    count = 0
    for item in parsed.files:
        if not item.url:
            continue
        save_release_file(organization, release, dist, item.url, item.data, item.headers)
        count += 1
    return count


def save_release_file(
    organization: Organization, release: str, dist: str, name: str, data: bytes, headers: dict | None = None
) -> tuple[ReleaseFile, bool]:
    stored = store_file(organization, data)
    obj, created = ReleaseFile.objects.update_or_create(
        organization=organization,
        release=release,
        dist=dist or "",
        name=name[:500],
        defaults={"file": stored, "headers": headers or {}},
    )
    return obj, created


# --- debug files ------------------------------------------------------------------------------


def create_debug_file(
    project: Project,
    data: bytes,
    name: str,
    debug_id: str | None = None,
    uploaded_by=None,
    stored: StoredFile | None = None,
) -> DebugFile:
    info: DifInfo = detect_dif(data, name)
    if debug_id:
        info.debug_id = normalize_dif_id(debug_id)
    if not info.debug_id:
        raise AssembleError("No se pudo determinar el debug id del archivo.")
    stored = stored or store_file(project.organization, data)
    debug_file, created = DebugFile.objects.get_or_create(
        project=project,
        file=stored,
        debug_id=info.debug_id,
        defaults={
            "code_id": info.code_id or "",
            "object_name": (info.object_name or name or "")[:500],
            "cpu_name": info.arch or "",
            "kind": info.kind,
            "features": info.features,
            "data": info.data,
            "uploaded_by": uploaded_by if getattr(uploaded_by, "pk", None) else None,
        },
    )
    return debug_file


def normalize_dif_id(value: str) -> str:
    """Debug ids keep their appendix (PDB age), lowercase: `uuid[-appendix]`."""
    text = (value or "").strip().lower()
    hexes = text.replace("-", "")
    if re.fullmatch(r"[0-9a-f]{32}", hexes):
        return normalize_debug_id(hexes)
    if re.fullmatch(r"[0-9a-f]{33,40}", hexes):
        return f"{normalize_debug_id(hexes[:32])}-{hexes[32:]}"
    return text[:64]


# --- retention --------------------------------------------------------------------------------


def cleanup_expired_chunks(now=None) -> int:
    now = now or timezone.now()
    old = FileChunk.objects.filter(created_at__lt=now - CHUNK_TTL)
    count = 0
    for chunk in old.iterator():
        storage.delete_key(storage.chunk_key(chunk.organization_id, chunk.checksum))
        count += 1
    old.delete()
    return count


def cleanup_orphan_files(now=None) -> int:
    """Delete stored files no artifact, release file or debug file references any more."""
    now = now or timezone.now()
    referenced = set(ArtifactBundleEntry.objects.values_list("file_id", flat=True).distinct())
    referenced |= set(ReleaseFile.objects.values_list("file_id", flat=True).distinct())
    referenced |= set(DebugFile.objects.values_list("file_id", flat=True).distinct())
    orphans = StoredFile.objects.filter(created_at__lt=now - timedelta(hours=1)).exclude(pk__in=referenced)
    count = 0
    for stored in orphans.iterator():
        storage.delete_key(stored.key)
        stored.delete()
        count += 1
    return count
