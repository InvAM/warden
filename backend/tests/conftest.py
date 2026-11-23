import gzip
import json
import uuid

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from orgs.models import Membership, Organization, Role
from orgs.services import create_project


def make_envelope(events=(), *, header=None, extra_items=(), use_length=True) -> bytes:
    """Build a Sentry envelope. `events` are dicts; `extra_items` are (item_header, payload_bytes)."""
    lines = [json.dumps(header or {}).encode()]
    items = [({"type": "event"}, json.dumps(e).encode()) for e in events] + list(extra_items)
    for item_header, payload in items:
        item_header = dict(item_header)
        if use_length:
            item_header["length"] = len(payload)
        lines.append(json.dumps(item_header).encode())
        lines.append(payload)
    return b"\n".join(lines) + b"\n"


def exception_event(exc_type="ValueError", value="boom", frames=None, **extra) -> dict:
    if frames is None:
        frames = [
            {"filename": "app/views.py", "module": "app.views", "function": "index", "lineno": 10, "in_app": True},
            {"filename": "app/utils.py", "module": "app.utils", "function": "helper", "lineno": 42, "in_app": True},
        ]
    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "python",
        "exception": {"values": [{"type": exc_type, "value": value, "stacktrace": {"frames": frames}}]},
    }
    event.update(extra)
    return event


@pytest.fixture
def make_user(db):
    def _make(email, name=""):
        return User.objects.create_user(email=email, name=name)

    return _make


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Pattern")


@pytest.fixture
def owner(org, make_user):
    user = make_user("owner@pattern.pe", "Olga Owner")
    Membership.objects.create(organization=org, user=user, role=Role.OWNER)
    return user


@pytest.fixture
def admin_user(org, make_user):
    user = make_user("admin@pattern.pe", "Ada Admin")
    Membership.objects.create(organization=org, user=user, role=Role.ADMIN)
    return user


@pytest.fixture
def member(org, make_user):
    user = make_user("member@pattern.pe", "Max Member")
    Membership.objects.create(organization=org, user=user, role=Role.MEMBER)
    return user


@pytest.fixture
def outsider(make_user):
    return make_user("outsider@pattern.pe", "Otto Outsider")


@pytest.fixture
def project(org):
    return create_project(org, "Backend", "django")


@pytest.fixture
def project_key(project):
    return project.keys.first()


@pytest.fixture
def api():
    def _client(user=None):
        client = APIClient()
        if user is not None:
            client.force_login(user)
        return client

    return _client


@pytest.fixture
def ingest(client, project, project_key):
    """POST an envelope (or raw body) to the project's envelope endpoint with header auth."""

    def _post(body, *, encoding=None, endpoint="envelope", auth=True, key=None, project_id=None, **headers):
        extra = dict(headers)
        if auth:
            extra["HTTP_X_SENTRY_AUTH"] = (
                f"Sentry sentry_key={key or project_key.public_key}, sentry_version=7, sentry_client=test/1.0"
            )
        if encoding:
            extra["HTTP_CONTENT_ENCODING"] = encoding
        return client.post(
            f"/api/{project_id or project.pk}/{endpoint}/",
            data=body,
            content_type="application/x-sentry-envelope",
            **extra,
        )

    return _post


@pytest.fixture
def send_event(ingest):
    def _send(event, **kwargs):
        response = ingest(make_envelope([event]), **kwargs)
        assert response.status_code == 200, response.content
        return response.json()["id"]

    return _send


def gzip_bytes(data: bytes) -> bytes:
    return gzip.compress(data)


# --- releases feature (apitokens / releases / symbols / sentryapi) ----------------------------


@pytest.fixture
def warden_files(settings, tmp_path):
    """Uploaded files go to a temporary directory; per-process caches start empty."""
    from releases.services import forget_known_releases
    from symbols import cache

    settings.WARDEN_FILES_DIR = str(tmp_path / "warden-files")
    cache.clear_all()
    forget_known_releases()
    yield tmp_path / "warden-files"
    cache.clear_all()
    forget_known_releases()


@pytest.fixture
def make_token(db):
    """Create a token: `make_token(org=org)` (org auth token) or `make_token(user=u, scopes=[...])`."""
    from apitokens.models import OrgAuthToken, UserApiToken
    from apitokens.tokens import generate_org_token, generate_user_token, hash_token

    def _make(*, org=None, user=None, scopes=None, **extra):
        if org is not None:
            raw = generate_org_token(org.slug)
            OrgAuthToken.objects.create(
                organization=org, name="CI", scopes=["org:ci"], token_hash=hash_token(raw), token_last_chars=raw[-4:]
            )
            return raw
        raw = generate_user_token()
        UserApiToken.objects.create(
            user=user,
            name="cli",
            scopes=scopes if scopes is not None else ["org:read", "project:read", "project:releases", "event:read"],
            token_hash=hash_token(raw),
            token_last_chars=raw[-4:],
            **extra,
        )
        return raw

    return _make


@pytest.fixture
def bearer():
    """An API client sending `Authorization: Bearer <token>`."""

    def _client(token):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    return _client


# --- platform access (access feature) ---------------------------------------------------------


@pytest.fixture
def pattern_admin(make_user):
    """A Pattern admin (platform role): not a member of any organization, acts as an owner everywhere."""
    from access.models import PlatformRole

    user = make_user("plataforma@pattern.pe", "Pia Plataforma")
    PlatformRole.objects.create(user=user, role="admin")
    return user


@pytest.fixture
def pattern_supervisor(make_user):
    """A Pattern supervisor (platform role): reads every organization, never writes."""
    from access.models import PlatformRole

    user = make_user("supervision@pattern.pe", "Sergio Supervisor")
    PlatformRole.objects.create(user=user, role="supervisor")
    return user
