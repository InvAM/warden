"""Helpers for the releases feature tests (bundles, chunk uploads, fixtures on disk)."""

import gzip
import hashlib
import io
import json
import zipfile
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
SOURCEMAPS = FIXTURES / "sourcemaps"
NATIVE = FIXTURES / "native"
PROGUARD = FIXTURES / "proguard"


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def fixture_bytes(relative: str) -> bytes:
    return (FIXTURES / relative).read_bytes()


def stacks() -> dict:
    return json.loads((SOURCEMAPS / "stacks.json").read_text())


def make_bundle(files: dict[str, dict], *, sysb: bool = True, **manifest_extra) -> bytes:
    """A sentry-cli style source bundle. `files` maps url -> {"data": bytes, "type": str, "headers": {...}}."""
    buf = io.BytesIO()
    manifest = {"files": {}, **manifest_extra}
    with zipfile.ZipFile(buf, "w") as archive:
        for index, (url, spec) in enumerate(files.items()):
            path = f"files/_/_/{index}-{url.rsplit('/', 1)[-1]}"
            archive.writestr(path, spec["data"])
            manifest["files"][path] = {"url": url, "type": spec.get("type", ""), "headers": spec.get("headers", {})}
        archive.writestr("manifest.json", json.dumps(manifest))
    data = buf.getvalue()
    return (b"SYSB\x02\x00\x00\x00" + data) if sysb else data


def chunked(data: bytes, size: int = 1024) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)] or [b""]


def upload_chunks(client, org_slug: str, data: bytes, size: int = 1024, gzip_chunks: bool = False) -> list[str]:
    """Upload `data` in chunks like sentry-cli; returns the chunk checksums."""
    chunks = chunked(data, size)
    files = {}
    for i, chunk in enumerate(chunks):
        content = gzip.compress(chunk) if gzip_chunks else chunk
        upload = io.BytesIO(content)
        upload.name = sha1(chunk)
        files.setdefault("file_gzip" if gzip_chunks else "file", []).append(upload)
        del i
    response = client.post(f"/api/0/organizations/{org_slug}/chunk-upload/", files, format="multipart")
    assert response.status_code == 200, response.content
    return [sha1(c) for c in chunks]


def esbuild_bundle_files(debug_id: str | None = None) -> dict[str, dict]:
    """The esbuild fixture as bundle entries (`~/assets/app.min.js` + map)."""
    base = SOURCEMAPS / "dist" / ("debugid" if debug_id else "esbuild")
    headers = {"debug-id": debug_id} if debug_id else {}
    return {
        "~/assets/app.min.js": {
            "data": (base / "app.min.js").read_bytes(),
            "type": "minified_source",
            "headers": {**headers, "sourcemap": "app.min.js.map"},
        },
        "~/assets/app.min.js.map": {
            "data": (base / "app.min.js.map").read_bytes(),
            "type": "source_map",
            "headers": headers,
        },
    }


def js_event(stack: dict, *, release: str | None = None, debug_id: str | None = None, **extra) -> dict:
    import uuid

    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "javascript",
        "exception": {
            "values": [
                {
                    "type": stack["type"],
                    "value": stack["value"],
                    "stacktrace": {"frames": [dict(f, in_app=True) for f in stack["frames"]]},
                }
            ]
        },
    }
    if release:
        event["release"] = release
    if debug_id:
        event["debug_meta"] = {
            "images": [{"type": "sourcemap", "code_file": stack["frames"][0]["abs_path"], "debug_id": debug_id}]
        }
    event.update(extra)
    return event
