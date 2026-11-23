"""Blob storage for uploaded chunks, artifact bundles, release files and debug files.

Everything goes through a Django `Storage`, so the files can move to S3 (django-storages) without code changes:
- default: `FileSystemStorage` rooted at `WARDEN_FILES_DIR` (env/setting; default `<backend>/media/warden-files`);
- if `settings.STORAGES` defines a `"warden-files"` alias, that storage is used instead.

Keys are content addressed (sha1) and namespaced by organization.
"""

import functools
import os
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage, storages

STORAGE_ALIAS = "warden-files"


def files_dir() -> Path:
    configured = getattr(settings, "WARDEN_FILES_DIR", None) or os.environ.get("WARDEN_FILES_DIR", "").strip()
    return Path(configured) if configured else Path(settings.BASE_DIR) / "media" / "warden-files"


@functools.cache
def _filesystem_storage(location: str) -> Storage:
    return FileSystemStorage(location=location)


def files_storage() -> Storage:
    if STORAGE_ALIAS in getattr(settings, "STORAGES", {}):
        return storages[STORAGE_ALIAS]
    return _filesystem_storage(str(files_dir()))


def chunk_key(org_id: int, checksum: str) -> str:
    return f"chunks/{org_id}/{checksum[:2]}/{checksum}"


def file_key(org_id: int, checksum: str) -> str:
    return f"files/{org_id}/{checksum[:2]}/{checksum}"


def save_bytes(key: str, data: bytes) -> str:
    storage = files_storage()
    if storage.exists(key):
        return key
    # Content-addressed: never rename (`get_available_name`) — a concurrent writer stores the same bytes.
    return storage.save(key, ContentFile(data)) if not storage.exists(key) else key


def read_bytes(key: str) -> bytes:
    with files_storage().open(key, "rb") as fh:
        return fh.read()


def delete_key(key: str) -> None:
    storage = files_storage()
    try:
        storage.delete(key)
    except OSError:
        pass
