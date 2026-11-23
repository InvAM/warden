"""Blob storage of normalized profiles (gzip-compressed JSON).

Keys look like `<project_id>/<YYYY>/<MM>/<DD>/<profile_id>.json.gz`. The default backend writes them under
`WARDEN_PROFILE_STORAGE_DIR` (default `backend/media/profiles/`, gitignored). Another backend (e.g. S3)
only has to implement `save`, `load`, `delete` and `exists`, and be returned by `get_storage()`; keys are
plain relative paths with `/`, valid as S3 object names.
"""

import gzip
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from . import conf


class BlobNotFound(Exception):
    pass


class FileSystemStorage:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        parts = [p for p in key.split("/") if p]
        if not parts or any(p in (".", "..") or "\\" in p or ":" in p for p in parts):
            raise ValueError(f"invalid blob key {key!r}")
        return self.root.joinpath(*parts)

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temporary file in the same directory, then rename: readers never see partial blobs.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def load(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except (FileNotFoundError, ValueError):
            raise BlobNotFound(key) from None

    def exists(self, key: str) -> bool:
        try:
            return self._path(key).is_file()
        except ValueError:
            return False

    def delete(self, key: str) -> None:
        try:
            path = self._path(key)
        except ValueError:
            return
        try:
            path.unlink()
        except FileNotFoundError:
            return
        # Remove the now-empty day/month/year directories (never the root).
        parent = path.parent
        while parent != self.root and self.root in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def get_storage() -> FileSystemStorage:
    return FileSystemStorage(conf.storage_dir())


def blob_key(project_id: int, timestamp: datetime, profile_id: str) -> str:
    return f"{project_id}/{timestamp:%Y/%m/%d}/{profile_id}.json.gz"


def encode_blob(document: dict) -> bytes:
    raw = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode()
    return gzip.compress(raw, compresslevel=6, mtime=0)


def decode_blob(data: bytes) -> dict:
    return json.loads(gzip.decompress(data))


def save_document(key: str, document: dict) -> int:
    data = encode_blob(document)
    get_storage().save(key, data)
    return len(data)


def load_document(key: str) -> dict:
    return decode_blob(get_storage().load(key))
