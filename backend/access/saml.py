"""SAML 2.0 single sign-on per organization (Warden is the service provider).

Flow:
1. `GET  /api/auth/saml/{org}/login?next=/path`  -> AuthnRequest (HTTP-Redirect) to the IdP, RelayState = next.
2. `POST /api/auth/saml/{org}/acs`  (cross-site POST from the IdP, CSRF-exempt) -> the response is validated
   (signature with the IdP certificate, issuer, audience, destination/recipient, timestamps, InResponseTo,
   replay) and the user is provisioned; then a 303 to step 3 with a one-time signed ticket.
3. `GET  /api/auth/saml/{org}/complete?ticket=...` (same-site navigation, so the existing session cookie is
   sent) -> Django login and redirect to RelayState.

The extra hop exists because the session cookie is SameSite=Lax: it is not sent on the IdP's cross-site
POST, so logging in there would replace a session opened with Google instead of extending it.

Sessions opened by SAML are scoped to the organizations they were opened for (see `warden.api`).
"""

import base64
import hashlib
import ipaddress
import logging
import re
import secrets
import socket
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from django.conf import settings
from django.contrib.auth import login
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.constants import OneLogin_Saml2_Constants
from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser
from onelogin.saml2.response import OneLogin_Saml2_Response
from onelogin.saml2.settings import OneLogin_Saml2_Settings

from accounts.models import User
from accounts.services import may_sign_in, org_allows_domain
from orgs.models import Invitation, Membership, Organization
from warden.api import SSO_ONLY_SESSION_KEY, SSO_ORGS_SESSION_KEY, session_sso_orgs

from . import audit
from .models import SamlConfig, SamlNonce, SamlNonceKind
from .signals import SAML_LOGIN_ATTR

logger = logging.getLogger("warden.sso")

MAX_SAML_RESPONSE_BYTES = 512 * 1024
MAX_METADATA_BYTES = 1024 * 1024
REQUEST_TTL = timedelta(minutes=10)
TICKET_TTL_SECONDS = 120
TICKET_SALT = "warden.saml.ticket"
NAME_FALLBACKS = (
    "name",
    "displayName",
    "http://schemas.microsoft.com/identity/claims/displayname",
    "urn:oid:2.16.840.1.113730.3.1.241",
)
GIVEN_NAMES = ("firstName", "givenName", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname")
SURNAMES = ("lastName", "surname", "sn", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname")


# --- URLs -------------------------------------------------------------------------------------


def _public(path: str) -> str:
    return f"{settings.WARDEN_PUBLIC_URL}{path}"


def sp_urls(org_slug: str) -> dict:
    base = f"/api/auth/saml/{org_slug}"
    return {
        "entityId": _public(f"{base}/metadata"),
        "acsUrl": _public(f"{base}/acs"),
        "metadataUrl": _public(f"{base}/metadata"),
        "loginUrl": _public(f"{base}/login"),
    }


# --- certificates & metadata ------------------------------------------------------------------

_PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", re.DOTALL)


class SamlConfigError(ValueError):
    """Invalid IdP configuration (message in Spanish, safe to show)."""


def split_certificates(text: str) -> list[str]:
    """Return the base64 bodies (no PEM armour, no whitespace) of the certificates in `text`."""
    text = (text or "").strip()
    if not text:
        return []
    bodies = _PEM_RE.findall(text) or [text]
    return ["".join(body.split()) for body in bodies if "".join(body.split())]


def load_certificate(body: str) -> x509.Certificate:
    try:
        return x509.load_der_x509_certificate(base64.b64decode(body, validate=True))
    except (ValueError, TypeError) as exc:
        raise SamlConfigError("El certificado X.509 del IdP no es válido.") from exc


def normalize_certificates(text: str) -> str:
    """Validate and return the certificates as PEM blocks."""
    pems = []
    for body in split_certificates(text):
        load_certificate(body)
        lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
        pems.append(f"-----BEGIN CERTIFICATE-----\n{lines}\n-----END CERTIFICATE-----")
    return "\n".join(pems)


def certificate_info(text: str) -> list[dict]:
    out = []
    for body in split_certificates(text):
        try:
            cert = load_certificate(body)
        except SamlConfigError:
            continue
        out.append(
            {
                "subject": cert.subject.rfc4514_string(),
                "notAfter": cert.not_valid_after_utc.isoformat().replace("+00:00", "Z"),
                "fingerprintSha256": cert.fingerprint(hashes.SHA256()).hex(":").upper(),
            }
        )
    return out


def parse_idp_metadata(xml: str) -> dict:
    """Extract entity id, SSO URL (HTTP-Redirect) and signing certificates from IdP metadata."""
    try:
        data = OneLogin_Saml2_IdPMetadataParser.parse(xml)
    except Exception as exc:  # lxml / parser errors
        raise SamlConfigError("Los metadatos del IdP no son XML SAML válido.") from exc
    idp = data.get("idp") or {}
    certs = (idp.get("x509certMulti") or {}).get("signing") or ([idp["x509cert"]] if idp.get("x509cert") else [])
    entity_id = idp.get("entityId") or ""
    sso_url = (idp.get("singleSignOnService") or {}).get("url") or ""
    if not entity_id or not sso_url or not certs:
        raise SamlConfigError(
            "Los metadatos no incluyen entity ID, URL de SSO (HTTP-Redirect) y certificado de firma del IdP."
        )
    return {"entity_id": entity_id, "sso_url": sso_url, "certificates": "\n".join(certs)}


def _check_public_host(hostname: str) -> None:
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError as exc:
        raise SamlConfigError("No se pudo resolver el host de la URL de metadatos.") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not address.is_global:
            raise SamlConfigError("La URL de metadatos apunta a una dirección interna.")


def _http_get(url: str) -> bytes:
    """Download metadata (no redirects, size-capped). Isolated so tests can replace it."""
    with requests.get(
        url,
        timeout=10,
        allow_redirects=False,
        stream=True,
        headers={"Accept": "application/samlmetadata+xml, application/xml, text/xml"},
    ) as response:
        if response.status_code != 200:
            raise SamlConfigError(f"La URL de metadatos respondió HTTP {response.status_code}.")
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > MAX_METADATA_BYTES:
                raise SamlConfigError("Los metadatos superan 1 MB.")
            chunks.append(chunk)
        return b"".join(chunks)


def fetch_idp_metadata(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" and not (settings.DEBUG and parts.scheme == "http"):
        raise SamlConfigError("La URL de metadatos debe usar https://.")
    if not parts.hostname:
        raise SamlConfigError("La URL de metadatos no es válida.")
    if not settings.DEBUG:
        _check_public_host(parts.hostname)
    try:
        raw = _http_get(url)
    except requests.RequestException as exc:
        logger.info("could not fetch IdP metadata: %s", type(exc).__name__)
        raise SamlConfigError("No se pudo descargar la URL de metadatos.") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SamlConfigError("Los metadatos no están en UTF-8.") from exc


# --- python3-saml settings --------------------------------------------------------------------


def build_settings(config: SamlConfig) -> dict:
    org_slug = config.organization.slug
    urls = sp_urls(org_slug)
    certs = split_certificates(config.idp_x509_cert)
    idp = {
        "entityId": config.idp_entity_id,
        "singleSignOnService": {"url": config.idp_sso_url, "binding": OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT},
    }
    if len(certs) > 1:
        idp["x509certMulti"] = {"signing": certs}
    else:
        idp["x509cert"] = certs[0] if certs else ""
    return {
        "strict": True,
        "debug": False,
        "sp": {
            "entityId": urls["entityId"],
            "assertionConsumerService": {"url": urls["acsUrl"], "binding": OneLogin_Saml2_Constants.BINDING_HTTP_POST},
            "NameIDFormat": OneLogin_Saml2_Constants.NAMEID_EMAIL_ADDRESS,
            "x509cert": "",
            "privateKey": "",
        },
        "idp": idp,
        "security": {
            "authnRequestsSigned": False,
            "wantMessagesSigned": False,
            # Either the Response or the Assertion must be signed (python3-saml always requires one).
            "wantAssertionsSigned": False,
            "wantAssertionsEncrypted": False,
            "wantNameId": False,
            "wantNameIdEncrypted": False,
            "wantAttributeStatement": False,
            "requestedAuthnContext": False,
            "rejectDeprecatedAlgorithm": True,
            "rejectUnsolicitedResponsesWithInResponseTo": True,
            "allowRepeatAttributeName": True,
            "signatureAlgorithm": OneLogin_Saml2_Constants.RSA_SHA256,
            "digestAlgorithm": OneLogin_Saml2_Constants.SHA256,
        },
    }


def sp_metadata(org_slug: str) -> str:
    urls = sp_urls(org_slug)
    sp_settings = OneLogin_Saml2_Settings(
        {
            "strict": True,
            "sp": {
                "entityId": urls["entityId"],
                "assertionConsumerService": {
                    "url": urls["acsUrl"],
                    "binding": OneLogin_Saml2_Constants.BINDING_HTTP_POST,
                },
                "NameIDFormat": OneLogin_Saml2_Constants.NAMEID_EMAIL_ADDRESS,
            },
            "security": {"wantAssertionsSigned": True},
        },
        sp_validation_only=True,
    )
    return sp_settings.get_sp_metadata()


def request_data(request) -> dict:
    """Describe the request as python3-saml expects, using the canonical public URL (not the Host
    header) so Destination / Recipient checks work behind the proxy."""
    parts = urlsplit(settings.WARDEN_PUBLIC_URL)
    return {
        "https": "on" if parts.scheme == "https" else "off",
        "http_host": parts.netloc.rsplit("@", 1)[-1],
        "script_name": parts.path.rstrip("/"),
        "path_info": request.path_info,
        "get_data": request.GET.copy(),
        "post_data": request.POST.copy(),
    }


# --- helpers ----------------------------------------------------------------------------------


def safe_next(value: str | None, default: str) -> str:
    """Only same-origin relative paths are accepted as RelayState / next."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return default
    if value.startswith(("/login", "/api/")) or any(ord(c) < 32 for c in value):
        return default
    return value[:2000]


def login_error(org_slug: str, code: str) -> HttpResponseRedirect:
    return HttpResponseRedirect("/login?" + urlencode({"org": org_slug, "sso_error": code}))


def _active_config(org_slug: str) -> SamlConfig | None:
    config = SamlConfig.objects.select_related("organization").filter(organization__slug=org_slug).first()
    if config is None or not config.enabled or not config.is_configured:
        return None
    return config


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def purge_expired_nonces() -> int:
    deleted, _ = SamlNonce.objects.filter(expires_at__lt=timezone.now()).delete()
    return deleted


def _first(attributes: dict, name: str) -> str:
    values = attributes.get(name) or []
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def extract_identity(config: SamlConfig, attributes: dict, nameid: str | None) -> tuple[str, str]:
    email = _first(attributes, config.attribute_email) if config.attribute_email else (nameid or "").strip()
    name = _first(attributes, config.attribute_name) if config.attribute_name else ""
    if not name:
        for candidate in NAME_FALLBACKS:
            name = _first(attributes, candidate)
            if name:
                break
    if not name:
        given = next((v for v in (_first(attributes, a) for a in GIVEN_NAMES) if v), "")
        family = next((v for v in (_first(attributes, a) for a in SURNAMES) if v), "")
        name = f"{given} {family}".strip()
    return email.lower(), name[:150]


@transaction.atomic
def provision(config: SamlConfig, email: str, name: str, request) -> User:
    """Create or update the user and make sure they belong to the organization (JIT)."""
    organization = config.organization
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email=email, name=name)
    elif name and user.name != name:
        user.name = name
        user.save(update_fields=["name"])
    if not Membership.objects.filter(organization=organization, user=user).exists():
        # Only this organization's invitation is accepted here: other organizations trust Google, not this IdP.
        invitation = Invitation.objects.filter(organization=organization, email=email).first()
        role = invitation.role if invitation else config.default_role
        Membership.objects.create(organization=organization, user=user, role=role)
        if invitation:
            invitation.delete()
        audit.log(
            request,
            organization,
            "member.add",
            target=user,
            data={"role": role, "via": "sso", "invitation": bool(invitation)},
            actor=None,
        )
    return user


# --- views ------------------------------------------------------------------------------------


def metadata_view(request, org):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    if not Organization.objects.filter(slug=org).exists():
        raise Http404
    return HttpResponse(sp_metadata(org), content_type="application/samlmetadata+xml; charset=utf-8")


def login_view(request, org):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    config = _active_config(org)
    if config is None:
        return login_error(org, "not_configured")
    auth = OneLogin_Saml2_Auth(request_data(request), old_settings=build_settings(config))
    next_url = safe_next(request.GET.get("next"), f"/{org}")
    redirect_url = auth.login(return_to=next_url)
    SamlNonce.objects.create(
        kind=SamlNonceKind.REQUEST,
        value=auth.get_last_request_id(),
        organization=config.organization,
        expires_at=timezone.now() + REQUEST_TTL,
    )
    return HttpResponseRedirect(redirect_url)


@csrf_exempt  # the IdP posts here cross-site; integrity comes from the XML signature
def acs_view(request, org):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    config = _active_config(org)
    if config is None:
        return login_error(org, "not_configured")
    encoded = request.POST.get("SAMLResponse", "")
    if not encoded or len(encoded) > MAX_SAML_RESPONSE_BYTES:
        return login_error(org, "invalid_response")
    organization = config.organization
    try:
        saml_settings = OneLogin_Saml2_Settings(build_settings(config))
        response = OneLogin_Saml2_Response(saml_settings, encoded)
        in_response_to = response.get_in_response_to()
        if in_response_to:
            consumed, _ = SamlNonce.objects.filter(
                kind=SamlNonceKind.REQUEST,
                value=in_response_to,
                organization=organization,
                expires_at__gt=timezone.now(),
            ).delete()
            if not consumed:
                logger.info("SAML response for org %s answers an unknown or expired request", organization.pk)
                return login_error(org, "invalid_response")
        response.is_valid(request_data(request), request_id=in_response_to, raise_exceptions=True)
    except Exception as exc:  # validation errors, malformed base64 / XML, signature failures
        logger.info("rejected SAML response for org %s: %s", organization.pk, str(exc)[:200])
        return login_error(org, "invalid_response")

    # Replay protection: an assertion is accepted once.
    assertion_id = response.get_assertion_id() or ""
    not_on_or_after = response.get_assertion_not_on_or_after()
    expires = timezone.now() + timedelta(minutes=10)
    if not_on_or_after:
        expires = max(expires, datetime.fromtimestamp(int(not_on_or_after), UTC) + timedelta(minutes=5))
    try:
        with transaction.atomic():
            SamlNonce.objects.create(
                kind=SamlNonceKind.ASSERTION,
                value=f"{organization.pk}:{assertion_id}"[:255],
                organization=organization,
                expires_at=expires,
            )
    except IntegrityError:
        logger.info("replayed SAML assertion for org %s", organization.pk)
        return login_error(org, "invalid_response")

    email, name = extract_identity(config, response.get_attributes(), response.get_nameid())
    try:
        validate_email(email)
    except ValidationError:
        return login_error(org, "no_email")
    # The IdP vouches for the email: the organization's own domains (and invitations) also let it in.
    if not (may_sign_in(email) or org_allows_domain(organization, email)):
        return login_error(org, "domain_not_allowed")
    user = provision(config, email, name, request)
    if not user.is_active:
        return login_error(org, "inactive")

    nonce = secrets.token_urlsafe(32)
    SamlNonce.objects.create(
        kind=SamlNonceKind.TICKET,
        value=_hash(nonce),
        organization=organization,
        expires_at=timezone.now() + timedelta(seconds=TICKET_TTL_SECONDS),
    )
    relay = safe_next(request.POST.get("RelayState"), f"/{org}")
    ticket = signing.dumps({"u": user.pk, "o": organization.pk, "n": nonce, "r": relay}, salt=TICKET_SALT)
    response = HttpResponseRedirect(f"/api/auth/saml/{org}/complete?" + urlencode({"ticket": ticket}))
    response.status_code = 303
    return response


def complete_view(request, org):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    try:
        payload = signing.loads(request.GET.get("ticket", ""), salt=TICKET_SALT, max_age=TICKET_TTL_SECONDS)
    except signing.BadSignature:
        return login_error(org, "expired")
    organization = Organization.objects.filter(slug=org, pk=payload.get("o")).first()
    if organization is None:
        return login_error(org, "expired")
    consumed, _ = SamlNonce.objects.filter(
        kind=SamlNonceKind.TICKET,
        value=_hash(str(payload.get("n", ""))),
        organization=organization,
        expires_at__gt=timezone.now(),
    ).delete()
    user = User.objects.filter(pk=payload.get("u"), is_active=True).first()
    if not consumed or user is None:
        return login_error(org, "expired")

    already = request.user.is_authenticated and request.user.pk == user.pk
    setattr(request, SAML_LOGIN_ATTR, True)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session[SSO_ORGS_SESSION_KEY] = sorted(session_sso_orgs(request) | {organization.pk})
    if not already:
        request.session[SSO_ONLY_SESSION_KEY] = True
    audit.log(request, organization, "sso.login", target=user)
    logger.info("user %s logged in with SAML for org %s", user.pk, organization.pk)
    return HttpResponseRedirect(safe_next(payload.get("r"), f"/{org}"))
