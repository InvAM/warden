"""Token generation, hashing and scope rules.

Formats follow Sentry so `sentry-cli` recognises them:
- personal tokens: `sntryu_` + 64 hex characters;
- organization tokens: `sntrys_` + base64(JSON payload with `org` and `url`) + `_` + base64 (no padding) of 32 random
  bytes. sentry-cli reads the Warden URL and the organization from the payload, so CI only needs the token.
"""

import base64
import hashlib
import json
import secrets
import time

from django.conf import settings

USER_PREFIX = "sntryu_"
ORG_PREFIX = "sntrys_"

# Scope implications: holding the key grants every scope in the value.
_IMPLIES = {
    "org:admin": {"org:write", "org:read", "member:read"},
    "org:write": {"org:read"},
    "project:admin": {"project:write", "project:read", "project:releases"},
    "project:write": {"project:read", "project:releases"},
    "event:admin": {"event:write", "event:read"},
    "event:write": {"event:read"},
    # Organization auth tokens (CI): releases, artifacts and debug files, plus the read lookups sentry-cli does.
    "org:ci": {"org:read", "project:read", "project:releases"},
}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_user_token() -> str:
    return USER_PREFIX + secrets.token_hex(32)


def generate_org_token(org_slug: str) -> str:
    payload = {
        "iat": time.time(),
        "url": settings.WARDEN_PUBLIC_URL,
        "region_url": settings.WARDEN_PUBLIC_URL,
        "org": org_slug,
    }
    encoded = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    secret = base64.b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    return f"{ORG_PREFIX}{encoded}_{secret}"


def expand_scopes(scopes) -> set[str]:
    out: set[str] = set()
    for scope in scopes or []:
        out.add(scope)
        out |= _IMPLIES.get(scope, set())
    return out


def has_scope(scopes, required: str) -> bool:
    return required in expand_scopes(scopes)
