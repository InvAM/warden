"""SCIM 2.0 provisioning (RFC 7643 / 7644) per organization, under `/scim/v2/{org}/`.

- Auth: `Authorization: Bearer <token>`; the token is generated in the organization's security settings
  and only its SHA-256 hash is stored (compared in constant time).
- `Users` are the organization's members plus users provisioned by SCIM and later deactivated. `id` is the
  Warden user id, `userName` the email. `active: false` removes the membership (and team memberships);
  `active: true` restores it with the SSO default role. DELETE removes the membership; the Warden account
  itself is never deleted (it may belong to other organizations). Owners cannot be deactivated via SCIM.
- `Groups` are teams. Group members must be users of the organization.
"""

import hashlib
import hmac
import json
import re
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from accounts.models import User
from accounts.services import domain_allowed, org_allows_domain
from orgs.models import Invitation, Membership, Organization, Role, Team, TeamMembership
from warden.api import iso

from . import audit
from .models import SamlConfig, ScimConfig, ScimIdentity

SCIM_CONTENT_TYPE = "application/scim+json"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
SPC_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
SCHEMA_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Schema"
RESOURCE_TYPE_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:ResourceType"
MAX_RESULTS = 200
MAX_BODY_BYTES = 1024 * 1024

_FILTER_RE = re.compile(r'^\s*([A-Za-z][\w.:\[\]" ]*?)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)
_MEMBER_PATH_RE = re.compile(r'^members\[\s*value\s+eq\s+"([^"]+)"\s*\]$', re.IGNORECASE)


class ScimError(Exception):
    def __init__(self, status: int, detail: str, scim_type: str | None = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.scim_type = scim_type


def scim_json(data, status: int = 200, location: str | None = None) -> HttpResponse:
    response = HttpResponse(json.dumps(data), status=status, content_type=SCIM_CONTENT_TYPE)
    if location:
        response["Location"] = location
    return response


def error_response(error: ScimError) -> HttpResponse:
    body = {"schemas": [ERROR_SCHEMA], "status": str(error.status), "detail": error.detail}
    if error.scim_type:
        body["scimType"] = error.scim_type
    response = scim_json(body, status=error.status)
    if error.status == 401:
        response["WWW-Authenticate"] = 'Bearer realm="warden-scim"'
    return response


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_DUMMY_HASH = hash_token("warden-scim-no-token")


def authenticate(request, org_slug: str) -> Organization:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise ScimError(401, "Falta el token SCIM (Authorization: Bearer).")
    config = ScimConfig.objects.select_related("organization").filter(organization__slug=org_slug).first()
    expected = config.token_hash if config is not None and config.token_hash else _DUMMY_HASH
    matches = hmac.compare_digest(hash_token(token), expected)
    if not matches or config is None or not config.token_hash:
        raise ScimError(401, "Token SCIM inválido.")
    now = timezone.now()
    if config.last_used_at is None or now - config.last_used_at > timedelta(minutes=1):
        ScimConfig.objects.filter(pk=config.pk).update(last_used_at=now)
    return config.organization


def base_url(org_slug: str) -> str:
    return f"{settings.WARDEN_PUBLIC_URL}/scim/v2/{org_slug}"


def parse_filter(raw: str | None, allowed: dict[str, str]) -> tuple[str, str] | None:
    """Parse `attr eq "value"` (the subset IdPs use). Returns (field, value) or None."""
    if not raw or not raw.strip():
        return None
    match = _FILTER_RE.match(raw)
    if not match:
        raise ScimError(400, 'Filtro no soportado: solo `atributo eq "valor"`.', "invalidFilter")
    attribute = match.group(1).strip().lower().replace(" ", "")
    attribute = re.sub(r"\[[^\]]*\]", "", attribute)  # emails[type eq "work"].value -> emails.value
    for prefix in (USER_SCHEMA.lower() + ":", GROUP_SCHEMA.lower() + ":"):
        if attribute.startswith(prefix):
            attribute = attribute[len(prefix) :]
    field = allowed.get(attribute)
    if field is None:
        raise ScimError(400, f"No se puede filtrar por `{match.group(1).strip()}`.", "invalidFilter")
    return field, match.group(2).replace('\\"', '"').replace("\\\\", "\\")


def paginate(request, total: int) -> tuple[int, int]:
    def _int(name: str, default: int) -> int:
        raw = request.GET.get(name)
        if raw in (None, ""):
            return default
        try:
            return int(raw)
        except ValueError:
            raise ScimError(400, f"Parámetro `{name}` inválido.", "invalidValue") from None

    start = max(1, _int("startIndex", 1))
    count = min(MAX_RESULTS, max(0, _int("count", 100)))
    return start, count


def list_response(resources: list[dict], total: int, start: int) -> HttpResponse:
    return scim_json(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": total,
            "startIndex": start,
            "itemsPerPage": len(resources),
            "Resources": resources,
        }
    )


def _bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise ScimError(400, "`active` debe ser booleano.", "invalidValue")


def _patch_operations(body: dict) -> list[dict]:
    operations = body.get("Operations")
    if not isinstance(operations, list) or not operations:
        raise ScimError(400, "El cuerpo PATCH necesita `Operations`.", "invalidSyntax")
    for operation in operations:
        if not isinstance(operation, dict) or str(operation.get("op", "")).lower() not in {"add", "replace", "remove"}:
            raise ScimError(400, "Operación PATCH inválida.", "invalidSyntax")
    return operations


# --- base view --------------------------------------------------------------------------------


@method_decorator(csrf_exempt, name="dispatch")  # bearer-token API, no cookies involved
class ScimView(View):
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def dispatch(self, request, *args, **kwargs):
        try:
            self.organization = authenticate(request, kwargs.pop("org"))
            self.body = {}
            if request.method in ("POST", "PUT", "PATCH"):
                if len(request.body) > MAX_BODY_BYTES:
                    raise ScimError(413, "El cuerpo es demasiado grande.")
                try:
                    self.body = json.loads(request.body or b"{}")
                except (ValueError, UnicodeDecodeError):
                    raise ScimError(400, "JSON inválido.", "invalidSyntax") from None
                if not isinstance(self.body, dict):
                    raise ScimError(400, "Se esperaba un objeto JSON.", "invalidSyntax")
            handler = getattr(self, request.method.lower(), None)
            if handler is None:
                raise ScimError(405, "Método no permitido.")
            return handler(request, *args, **kwargs)
        except ScimError as error:
            return error_response(error)

    def http_method_not_allowed(self, request, *args, **kwargs):
        return error_response(ScimError(405, "Método no permitido."))

    @property
    def base(self) -> str:
        return base_url(self.organization.slug)

    def log(self, action: str, target=None, data: dict | None = None):
        audit.log(
            self.request, self.organization, action, target=target, data={**(data or {}), "via": "scim"}, actor=None
        )


# --- users ------------------------------------------------------------------------------------


def _split_name(name: str) -> tuple[str, str]:
    parts = name.split(None, 1)
    return (parts[0] if parts else ""), (parts[1] if len(parts) > 1 else "")


def _name_from_body(body: dict) -> str:
    name = body.get("name") if isinstance(body.get("name"), dict) else {}
    for candidate in (
        body.get("displayName"),
        name.get("formatted"),
        " ".join(p for p in (name.get("givenName"), name.get("familyName")) if isinstance(p, str) and p),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()[:150]
    return ""


class UsersMixin:
    def users(self):
        org = self.organization
        return (
            User.objects.filter(Q(memberships__organization=org) | Q(scim_identities__organization=org))
            .distinct()
            .order_by("pk")
        )

    def get_user(self, user_id: str) -> User:
        if not str(user_id).isdigit():
            raise ScimError(404, "Usuario no encontrado.")
        user = self.users().filter(pk=int(user_id)).first()
        if user is None:
            raise ScimError(404, "Usuario no encontrado.")
        return user

    def membership(self, user: User) -> Membership | None:
        return Membership.objects.filter(organization=self.organization, user=user).first()

    def identity(self, user: User, create: bool = False) -> ScimIdentity | None:
        if create:
            identity, _ = ScimIdentity.objects.get_or_create(organization=self.organization, user=user)
            return identity
        return ScimIdentity.objects.filter(organization=self.organization, user=user).first()

    def resource(self, user: User) -> dict:
        membership = self.membership(user)
        identity = self.identity(user)
        given, family = _split_name(user.name)
        created = (identity.created_at if identity else None) or (membership.created_at if membership else None)
        modified = identity.updated_at if identity else created
        data = {
            "schemas": [USER_SCHEMA],
            "id": str(user.pk),
            "userName": user.email,
            "name": {"formatted": user.name, "givenName": given, "familyName": family},
            "displayName": user.display_name,
            "emails": [{"value": user.email, "type": "work", "primary": True}],
            "active": membership is not None,
            "groups": [
                {"value": str(t.pk), "display": t.name, "$ref": f"{self.base}/Groups/{t.pk}"}
                for t in Team.objects.filter(organization=self.organization, memberships__user=user).order_by("pk")
            ],
            "meta": {
                "resourceType": "User",
                "created": iso(created or user.date_joined),
                "lastModified": iso(modified or user.date_joined),
                "location": f"{self.base}/Users/{user.pk}",
            },
        }
        if identity and identity.external_id:
            data["externalId"] = identity.external_id
        return data

    def default_role(self) -> str:
        config = SamlConfig.objects.filter(organization=self.organization).first()
        return config.default_role if config else Role.MEMBER

    def set_active(self, user: User, active: bool) -> None:
        membership = self.membership(user)
        if active and membership is None:
            invitation = Invitation.objects.filter(organization=self.organization, email=user.email).first()
            role = invitation.role if invitation else self.default_role()
            Membership.objects.create(organization=self.organization, user=user, role=role)
            if invitation:
                invitation.delete()
            self.log("member.add", target=user, data={"role": role})
        elif not active and membership is not None:
            if membership.role == Role.OWNER:
                raise ScimError(400, "Los propietarios no se pueden desactivar desde SCIM.", "mutability")
            if membership.platform_managed:
                raise ScimError(400, "Los accesos administrados por Pattern no se cambian desde SCIM.", "mutability")
            membership.delete()
            self.log("member.remove", target=user, data={"role": membership.role})

    def update_name(self, user: User, name: str) -> None:
        """The display name is global: only the organization that alone holds the account may change it."""
        if not name or name == user.name:
            return
        if Membership.objects.filter(user=user).exclude(organization=self.organization).exists() and user.name:
            return
        user.name = name
        user.save(update_fields=["name"])


class UsersView(UsersMixin, ScimView):
    FILTERS = {"username": "email", "externalid": "external_id", "emails.value": "email", "emails": "email", "id": "pk"}

    def get(self, request):
        users = self.users()
        parsed = parse_filter(request.GET.get("filter"), self.FILTERS)
        if parsed:
            field, value = parsed
            if field == "email":
                users = users.filter(email__iexact=value)
            elif field == "external_id":
                users = users.filter(
                    scim_identities__organization=self.organization, scim_identities__external_id=value
                )
            else:
                users = users.filter(pk=int(value)) if value.isdigit() else users.none()
        total = users.count()
        start, count = paginate(request, total)
        page = list(users[start - 1 : start - 1 + count]) if count else []
        return list_response([self.resource(u) for u in page], total, start)

    @transaction.atomic
    def post(self, request):
        body = self.body
        email = str(body.get("userName") or "").strip().lower()
        if not email:
            emails = body.get("emails") if isinstance(body.get("emails"), list) else []
            email = next((str(e.get("value", "")).strip().lower() for e in emails if isinstance(e, dict)), "")
        try:
            validate_email(email)
        except ValidationError:
            raise ScimError(400, "`userName` debe ser un correo válido.", "invalidValue") from None
        if not (domain_allowed(email) or org_allows_domain(self.organization, email)):
            raise ScimError(400, "El dominio de ese correo no está permitido.", "invalidValue")
        name = _name_from_body(body)
        active = _bool(body.get("active", True))
        user = User.objects.filter(email=email).first()
        if user is not None and (self.membership(user) is not None or self.identity(user) is not None):
            raise ScimError(409, "Ese usuario ya existe en la organización.", "uniqueness")
        if user is None:
            user = User.objects.create_user(email=email, name=name)
        else:
            self.update_name(user, name)
        identity = self.identity(user, create=True)
        external_id = str(body.get("externalId") or "")[:255]
        if external_id:
            identity.external_id = external_id
            identity.save(update_fields=["external_id", "updated_at"])
        self.set_active(user, active)
        return scim_json(self.resource(user), status=201, location=f"{self.base}/Users/{user.pk}")


class UserDetailView(UsersMixin, ScimView):
    def get(self, request, user_id):
        return scim_json(self.resource(self.get_user(user_id)))

    @transaction.atomic
    def put(self, request, user_id):
        user = self.get_user(user_id)
        body = self.body
        user_name = str(body.get("userName") or "").strip().lower()
        if user_name and user_name != user.email:
            raise ScimError(400, "`userName` (correo) no se puede cambiar.", "mutability")
        identity = self.identity(user, create=True)
        identity.external_id = str(body.get("externalId") or "")[:255]
        identity.save(update_fields=["external_id", "updated_at"])
        self.update_name(user, _name_from_body(body))
        if "active" in body:
            self.set_active(user, _bool(body["active"]))
        return scim_json(self.resource(user))

    @transaction.atomic
    def patch(self, request, user_id):
        user = self.get_user(user_id)
        identity = self.identity(user, create=True)
        for operation in _patch_operations(self.body):
            op = str(operation["op"]).lower()
            path = str(operation.get("path") or "").strip()
            value = operation.get("value")
            if not path:
                if not isinstance(value, dict):
                    raise ScimError(400, "Se esperaba un objeto en `value`.", "invalidValue")
                changes = value
            else:
                changes = {path: None if op == "remove" else value}
            for key, item in changes.items():
                self._apply(user, identity, key, item, op)
        identity.save()
        return scim_json(self.resource(user))

    def _apply(self, user, identity, key: str, value, op: str) -> None:
        normalized = key.strip()
        lowered = normalized.lower()
        if lowered.startswith(USER_SCHEMA.lower() + ":"):
            lowered = lowered[len(USER_SCHEMA) + 1 :]
        if lowered == "active":
            self.set_active(user, _bool(value) if op != "remove" else False)
        elif lowered == "externalid":
            identity.external_id = "" if op == "remove" or value is None else str(value)[:255]
        elif lowered in ("displayname", "name.formatted"):
            if isinstance(value, str):
                self.update_name(user, value.strip()[:150])
        elif lowered == "name":
            if isinstance(value, dict):
                self.update_name(user, _name_from_body({"name": value}))
        elif lowered in ("name.givenname", "name.familyname"):
            if isinstance(value, str) and value.strip():
                given, family = _split_name(user.name)
                given, family = (value.strip(), family) if lowered.endswith("givenname") else (given, value.strip())
                self.update_name(user, f"{given} {family}".strip()[:150])
        elif lowered == "username":
            if str(value or "").strip().lower() != user.email:
                raise ScimError(400, "`userName` (correo) no se puede cambiar.", "mutability")
        # Other attributes (emails, title, addresses, enterprise extension...) are accepted and ignored.

    @transaction.atomic
    def delete(self, request, user_id):
        user = self.get_user(user_id)
        self.set_active(user, False)
        ScimIdentity.objects.filter(organization=self.organization, user=user).delete()
        return HttpResponse(status=204)


# --- groups (teams) ---------------------------------------------------------------------------


class GroupsMixin(UsersMixin):
    def group_resource(self, team: Team, include_members: bool = True) -> dict:
        data = {
            "schemas": [GROUP_SCHEMA],
            "id": str(team.pk),
            "displayName": team.name,
            "meta": {
                "resourceType": "Group",
                "created": iso(team.created_at),
                "lastModified": iso(team.created_at),
                "location": f"{self.base}/Groups/{team.pk}",
            },
        }
        if team.external_id:
            data["externalId"] = team.external_id
        if include_members:
            data["members"] = [
                {"value": str(m.user_id), "display": m.user.email, "$ref": f"{self.base}/Users/{m.user_id}"}
                for m in team.memberships.select_related("user").order_by("user_id")
            ]
        return data

    def get_team(self, group_id: str) -> Team:
        team = self.organization.teams.filter(pk=int(group_id)).first() if str(group_id).isdigit() else None
        if team is None:
            raise ScimError(404, "Grupo no encontrado.")
        return team

    def member_ids(self, value) -> list[int]:
        if value is None:
            return []
        if isinstance(value, dict):
            value = [value]
        if not isinstance(value, list):
            raise ScimError(400, "`members` debe ser una lista.", "invalidValue")
        ids = []
        for item in value:
            raw = str(item.get("value", "")) if isinstance(item, dict) else ""
            if not raw.isdigit():
                raise ScimError(400, "Miembro de grupo inválido.", "invalidValue")
            ids.append(int(raw))
        known = set(self.users().filter(pk__in=ids).values_list("pk", flat=True))
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ScimError(400, f"Usuario {unknown[0]} no existe en la organización.", "invalidValue")
        return ids

    def add_members(self, team: Team, ids: list[int]) -> None:
        active = set(
            Membership.objects.filter(organization=self.organization, user_id__in=ids).values_list("user_id", flat=True)
        )
        existing = set(team.memberships.values_list("user_id", flat=True))
        emails = dict(User.objects.filter(pk__in=ids).values_list("pk", "email"))
        for user_id in ids:
            if user_id in active and user_id not in existing:
                TeamMembership.objects.create(team=team, user_id=user_id)
                existing.add(user_id)
                self.log("team.member_add", target=team, data={"userId": user_id, "email": emails.get(user_id)})

    def remove_members(self, team: Team, ids: list[int] | None) -> None:
        memberships = team.memberships.all() if ids is None else team.memberships.filter(user_id__in=ids)
        for membership in list(memberships.select_related("user")):
            membership.delete()
            data = {"userId": membership.user_id, "email": membership.user.email}
            self.log("team.member_remove", target=team, data=data)

    def set_members(self, team: Team, ids: list[int]) -> None:
        current = set(team.memberships.values_list("user_id", flat=True))
        self.remove_members(team, [i for i in current if i not in set(ids)])
        self.add_members(team, ids)

    def rename(self, team: Team, name) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ScimError(400, "`displayName` es obligatorio.", "invalidValue")
        name = name.strip()[:100]
        if name == team.name:
            return
        if self.organization.teams.filter(name__iexact=name).exclude(pk=team.pk).exists():
            raise ScimError(409, "Ya existe un grupo con ese nombre.", "uniqueness")
        old = team.name
        team.name = name
        team.save(update_fields=["name"])
        self.log("team.rename", target=team, data={"from": old, "to": name})


class GroupsView(GroupsMixin, ScimView):
    FILTERS = {"displayname": "name", "externalid": "external_id", "id": "pk"}

    def get(self, request):
        teams = self.organization.teams.order_by("pk")
        parsed = parse_filter(request.GET.get("filter"), self.FILTERS)
        if parsed:
            field, value = parsed
            if field == "name":
                teams = teams.filter(name__iexact=value)
            elif field == "external_id":
                teams = teams.filter(external_id=value)
            else:
                teams = teams.filter(pk=int(value)) if value.isdigit() else teams.none()
        excluded = (request.GET.get("excludedAttributes") or "").lower()
        total = teams.count()
        start, count = paginate(request, total)
        page = list(teams[start - 1 : start - 1 + count]) if count else []
        resources = [self.group_resource(t, include_members="members" not in excluded) for t in page]
        return list_response(resources, total, start)

    @transaction.atomic
    def post(self, request):
        name = self.body.get("displayName")
        if not isinstance(name, str) or not name.strip():
            raise ScimError(400, "`displayName` es obligatorio.", "invalidValue")
        name = name.strip()[:100]
        if self.organization.teams.filter(name__iexact=name).exists():
            raise ScimError(409, "Ya existe un grupo con ese nombre.", "uniqueness")
        ids = self.member_ids(self.body.get("members"))
        team = Team.objects.create(
            organization=self.organization, name=name, external_id=str(self.body.get("externalId") or "")[:255]
        )
        self.log("team.create", target=team)
        self.add_members(team, ids)
        return scim_json(self.group_resource(team), status=201, location=f"{self.base}/Groups/{team.pk}")


class GroupDetailView(GroupsMixin, ScimView):
    def get(self, request, group_id):
        excluded = (request.GET.get("excludedAttributes") or "").lower()
        return scim_json(self.group_resource(self.get_team(group_id), include_members="members" not in excluded))

    @transaction.atomic
    def put(self, request, group_id):
        team = self.get_team(group_id)
        self.rename(team, self.body.get("displayName"))
        external_id = str(self.body.get("externalId") or "")[:255]
        if external_id != team.external_id:
            team.external_id = external_id
            team.save(update_fields=["external_id"])
        self.set_members(team, self.member_ids(self.body.get("members") or []))
        return scim_json(self.group_resource(team))

    @transaction.atomic
    def patch(self, request, group_id):
        team = self.get_team(group_id)
        for operation in _patch_operations(self.body):
            op = str(operation["op"]).lower()
            path = str(operation.get("path") or "").strip()
            value = operation.get("value")
            member_match = _MEMBER_PATH_RE.match(path)
            lowered = path.lower()
            if member_match and op == "remove":
                ids = [int(member_match.group(1))] if member_match.group(1).isdigit() else []
                self.remove_members(team, ids)
            elif lowered == "members":
                if op == "add":
                    self.add_members(team, self.member_ids(value))
                elif op == "remove":
                    self.remove_members(team, None if value in (None, []) else self.member_ids(value))
                else:
                    self.set_members(team, self.member_ids(value))
            elif lowered == "displayname":
                self.rename(team, value)
            elif lowered == "externalid":
                team.external_id = "" if op == "remove" or value is None else str(value)[:255]
                team.save(update_fields=["external_id"])
            elif not path and isinstance(value, dict):
                if "displayName" in value:
                    self.rename(team, value["displayName"])
                if "externalId" in value:
                    team.external_id = str(value["externalId"] or "")[:255]
                    team.save(update_fields=["external_id"])
                if "members" in value:
                    ids = self.member_ids(value["members"])
                    if op == "add":
                        self.add_members(team, ids)
                    else:
                        self.set_members(team, ids)
            else:
                raise ScimError(400, f"Ruta PATCH no soportada: `{path}`.", "invalidPath")
        return scim_json(self.group_resource(team))

    @transaction.atomic
    def delete(self, request, group_id):
        team = self.get_team(group_id)
        self.log("team.delete", target=team)
        team.delete()
        return HttpResponse(status=204)


# --- discovery --------------------------------------------------------------------------------


def _attribute(name, type_="string", multi=False, required=False, mutability="readWrite", unique="none", sub=None):
    data = {
        "name": name,
        "type": type_,
        "multiValued": multi,
        "required": required,
        "caseExact": False,
        "mutability": mutability,
        "returned": "default",
        "uniqueness": unique,
    }
    if sub:
        data["subAttributes"] = sub
    return data


USER_SCHEMA_DEF = {
    "id": USER_SCHEMA,
    "name": "User",
    "description": "Miembro de la organización en Warden",
    "attributes": [
        _attribute("userName", required=True, mutability="immutable", unique="server"),
        _attribute(
            "name",
            "complex",
            sub=[_attribute("formatted"), _attribute("givenName"), _attribute("familyName")],
        ),
        _attribute("displayName"),
        _attribute(
            "emails",
            "complex",
            multi=True,
            sub=[_attribute("value"), _attribute("type"), _attribute("primary", "boolean")],
        ),
        _attribute("active", "boolean"),
        _attribute(
            "groups", "complex", multi=True, mutability="readOnly", sub=[_attribute("value"), _attribute("display")]
        ),
    ],
}
GROUP_SCHEMA_DEF = {
    "id": GROUP_SCHEMA,
    "name": "Group",
    "description": "Equipo de Warden",
    "attributes": [
        _attribute("displayName", required=True, unique="server"),
        _attribute(
            "members", "complex", multi=True, sub=[_attribute("value"), _attribute("display", mutability="readOnly")]
        ),
    ],
}


def _resource_types(base: str) -> list[dict]:
    return [
        {
            "schemas": [RESOURCE_TYPE_SCHEMA],
            "id": "User",
            "name": "User",
            "endpoint": "/Users",
            "description": "Miembros",
            "schema": USER_SCHEMA,
            "meta": {"resourceType": "ResourceType", "location": f"{base}/ResourceTypes/User"},
        },
        {
            "schemas": [RESOURCE_TYPE_SCHEMA],
            "id": "Group",
            "name": "Group",
            "endpoint": "/Groups",
            "description": "Equipos",
            "schema": GROUP_SCHEMA,
            "meta": {"resourceType": "ResourceType", "location": f"{base}/ResourceTypes/Group"},
        },
    ]


def _schemas(base: str) -> list[dict]:
    return [
        {
            **USER_SCHEMA_DEF,
            "schemas": [SCHEMA_SCHEMA],
            "meta": {"resourceType": "Schema", "location": f"{base}/Schemas/{USER_SCHEMA}"},
        },
        {
            **GROUP_SCHEMA_DEF,
            "schemas": [SCHEMA_SCHEMA],
            "meta": {"resourceType": "Schema", "location": f"{base}/Schemas/{GROUP_SCHEMA}"},
        },
    ]


class ServiceProviderConfigView(ScimView):
    def get(self, request):
        return scim_json(
            {
                "schemas": [SPC_SCHEMA],
                "documentationUri": f"{settings.WARDEN_PUBLIC_URL}/",
                "patch": {"supported": True},
                "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
                "filter": {"supported": True, "maxResults": MAX_RESULTS},
                "changePassword": {"supported": False},
                "sort": {"supported": False},
                "etag": {"supported": False},
                "authenticationSchemes": [
                    {
                        "type": "oauthbearertoken",
                        "name": "OAuth Bearer Token",
                        "description": "Token SCIM de la organización (Authorization: Bearer <token>)",
                        "primary": True,
                    }
                ],
                "meta": {"resourceType": "ServiceProviderConfig", "location": f"{self.base}/ServiceProviderConfig"},
            }
        )


class SchemasView(ScimView):
    def get(self, request, schema_id=None):
        schemas = _schemas(self.base)
        if schema_id is None:
            return list_response(schemas, len(schemas), 1)
        for schema in schemas:
            if schema["id"] == schema_id:
                return scim_json(schema)
        raise ScimError(404, "Esquema no encontrado.")


class ResourceTypesView(ScimView):
    def get(self, request, type_id=None):
        types = _resource_types(self.base)
        if type_id is None:
            return list_response(types, len(types), 1)
        for resource_type in types:
            if resource_type["id"] == type_id:
                return scim_json(resource_type)
        raise ScimError(404, "Tipo de recurso no encontrado.")
