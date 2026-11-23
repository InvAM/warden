"""Stack frame -> source file URL, through the project's code mappings.

A code mapping says: frames whose path starts with `stack_root` live in `repository` at `branch`, under
`source_root`. Example: stack root `webpack:///./src/` + source root `frontend/src/` maps
`webpack:///./src/pages/Home.tsx` to `frontend/src/pages/Home.tsx`.
"""

import posixpath
from urllib.parse import quote

from .models import CodeMapping

MAX_FRAMES = 500


def _clean(path) -> str | None:
    if not isinstance(path, str):
        return None
    path = path.strip().split("?", 1)[0].split("#", 1)[0].replace("\\", "/")
    if not path or path[0] in "<[" or path in {"native", "unknown"}:
        return None
    return path


def _strip_root(path: str, stack_root: str) -> str | None:
    """The part of `path` after `stack_root`, or None when it does not start with it (on a segment boundary)."""
    if not stack_root:
        return path
    if not path.startswith(stack_root):
        return None
    rest = path[len(stack_root) :]
    if stack_root.endswith(("/", ":")) or not rest or rest.startswith("/"):
        return rest
    return None  # "apps" must not match "appstore/x.py"


def mapped_path(stack_root: str, source_root: str, frame: dict) -> str | None:
    """Repository-relative path for `frame` (keys `filename`, `abs_path`), or None."""
    stack_root = (stack_root or "").replace("\\", "/")
    source_root = (source_root or "").replace("\\", "/").strip("/")
    candidates = []
    for value in (frame.get("filename"), frame.get("abs_path")):
        cleaned = _clean(value)
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)
    for path in candidates:
        rest = _strip_root(path, stack_root)
        if rest is None:
            continue
        rest = rest.lstrip("/")
        while rest.startswith("./"):
            rest = rest[2:].lstrip("/")
        if not rest or "://" in rest:
            continue
        joined = posixpath.normpath(posixpath.join(source_root, rest) if source_root else rest)
        if joined in {".", ".."} or joined.startswith(("../", "/")):
            continue  # never point outside the repository
        return joined
    return None


def github_blob_url(full_name: str, branch: str, path: str, lineno=None) -> str:
    url = f"https://github.com/{full_name}/blob/{quote(branch, safe='/')}/{quote(path, safe='/')}"
    if isinstance(lineno, int) and not isinstance(lineno, bool) and lineno > 0:
        url += f"#L{lineno}"
    return url


def ordered_mappings(project) -> list[CodeMapping]:
    mappings = list(CodeMapping.objects.filter(project=project).select_related("repository"))
    # Most specific (longest) stack root first; ties by creation order.
    return sorted(mappings, key=lambda m: (-len(m.stack_root or ""), m.pk))


def resolve_frame(mappings: list[CodeMapping], frame: dict) -> dict | None:
    if frame.get("in_app") is False:
        return None
    for mapping in mappings:
        path = mapped_path(mapping.stack_root, mapping.source_root, frame)
        if path is None:
            continue
        repo = mapping.repository
        return {
            "url": github_blob_url(repo.full_name, mapping.branch, path, frame.get("lineno")),
            "provider": repo.provider,
            "repository": repo.full_name,
            "path": path,
            "branch": mapping.branch,
            "mappingId": mapping.pk,
        }
    return None
